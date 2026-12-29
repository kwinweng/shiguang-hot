"""测试私有临时目录隔离与安全清理（item:1106）。

仅作用于测试侧，不修改生产代码路径或业务逻辑：
1. 每次测试运行在工作区以外安全新建 0700 私有临时目录（Mini 优先外置盘）；
   若临时目录不可用则明确报错停止，绝不回落到工作区、真实数据或共享世界可写目录。
2. 所有测试默认落盘路径（TMPDIR、翻译缓存/待译/锁、站点归档、媒体/缓存/日志及
   pytest cache/basetemp）均重定向到本次私有临时目录，并通过环境变量与
   pybootstrap/sitecustomize.py 让子进程自动沿用，互不覆盖。
3. 收尾先等待本会话启动的活跃子进程退出，在成功、失败、异常及可捕获中断
   （SIGINT/SIGTERM）下自动清理本次自建目录并保留原失败与退出状态；
   清理前严格核对目录身份（base_dev/ino、dir_dev/ino/uid、标记文件 token/pid、
   O_NOFOLLOW 防软链替换与越界），异常则保留并向 stderr 报告；
   绝不跟随软链接、不按名称批删、不清父目录、不扫删历史残留、不动旧 var/ 或项目文件。
"""
from __future__ import annotations

import atexit
import hashlib
import importlib.abc
import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
import types
import weakref
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_TMP_ROOT = 'SHIGUANG_TEST_TMP_ROOT'
ENV_TMP_BASE = 'SHIGUANG_TEST_TMP_BASE'
OWNER_MARKER = '.shiguang-test-tmp-owner.json'

# 仅针对生产模块中默认落到 <repo>/var/rebang/... 的模块常量做测试期重定向。
# (module_name, attr_name, relative_path_under_run_root)
_MODULE_DEFAULT_REDIRECTS: tuple[tuple[str, str, str], ...] = (
    ('rebang.archive.build', 'DEFAULT_ARCHIVE_DIR', 'var/rebang/archive'),
    ('rebang.translate', 'DEFAULT_CACHE', 'var/rebang/translate/cache.json'),
    ('rebang.translate.pregate', 'DEFAULT_TRANSLATE_CACHE', 'var/rebang/translate/cache.json'),
    ('rebang.translate.pregate', 'DEFAULT_PREGATE_CACHE', 'var/rebang/translate/decision-pregate-cache.json'),
    ('rebang.tgmeta', 'DEFAULT_STORE', 'var/rebang/cache/tgmeta.json'),
    ('rebang.ingest.core', 'DEFAULT_CACHE', 'var/rebang/cache/ingest'),
    ('rebang.ingest.adapters.first_seen', 'DEFAULT_FIRST_SEEN_PATH', 'var/rebang/cache/first_seen.json'),
    ('rebang.hotsearch.archive', 'DEFAULT_DIR', 'var/rebang/hotsearch-archive'),
    ('rebang.brief.generate', 'DEFAULT_ARCHIVE_DIR', 'var/rebang/brief-archive'),
    ('rebang.brief.generate', 'DEFAULT_STATE_DIR', 'var/rebang/brief-state'),
    ('rebang.brief.generate', 'DEFAULT_LOG_PATH', 'var/rebang/logs/brief.jsonl'),
    ('rebang.learn_map.generate', 'DEFAULT_ARCHIVE_DIR', 'var/rebang/learn-map'),
    ('rebang.learn_map.generate', 'DEFAULT_PRIVATE_DIR', 'var/rebang/learn-map-private'),
    ('rebang.learn_map.generate', 'DEFAULT_LOGS_DIR', 'var/rebang/logs'),
    ('rebang.learn_map.generate', 'DEFAULT_LOG_PATH', 'var/rebang/logs/learn-map.jsonl'),
    ('rebang.bloggers.run', 'YOUTUBE_CACHE', 'var/rebang/cache/youtube-watch.json'),
    ('rebang.bloggers.media', 'MEDIA_DIR', 'var/rebang/media'),
    ('rebang.bloggers.weibo', 'DEFAULT_OUTPUT', 'var/rebang/weibo-crawler'),
    ('rebang.bloggers.weread', 'BOOKS_CACHE', 'var/rebang/cache/weread-books.json'),
    ('rebang.audit.source_value', 'DEFAULT_ARCHIVE_DIR', 'var/rebang/archive'),
    ('rebang.audit.source_value', 'DEFAULT_EVENTS_SHADOW_DIR', 'var/rebang/events-shadow'),
    ('rebang.audit.source_value', 'DEFAULT_OUT_DIR', 'var/rebang/reports'),
    ('rebang.longform_points.generate', 'DEFAULT_ARCHIVE_DIR', 'var/rebang/longform-points'),
    ('rebang.longform_points.generate', 'DEFAULT_LOGS_DIR', 'var/rebang/logs'),
    ('rebang.events_shadow.cluster', 'DEFAULT_BRIEF_LOG_PATH', 'var/rebang/logs/brief.jsonl'),
)

_REDIRECT_MAP: dict[str, list[tuple[str, str]]] = {}
for _mod, _attr, _rel in _MODULE_DEFAULT_REDIRECTS:
    _REDIRECT_MAP.setdefault(_mod, []).append((_attr, _rel))


class TestTempIsolationError(RuntimeError):
    """无法安全建立或校验测试私有临时目录时抛出，绝不静默回落。"""

    __test__ = False


def _is_forbidden_real_data_dir(path: Path) -> bool:
    """拒绝指向真实生产发布目录、用户凭据目录或含生产库目录。"""
    parts_lower = [p.lower() for p in path.parts]
    if 'shiguang-news-publish' in parts_lower:
        return True
    for i in range(len(parts_lower) - 1):
        if parts_lower[i] == '.config' and parts_lower[i + 1] == 'rebang':
            return True
    return False


def _is_inside_or_contains(path: Path, repo_root: Path) -> bool:
    return path.is_relative_to(repo_root) or repo_root.is_relative_to(path)


def _normalize_darwin_var_tmp(raw: str) -> Path:
    """macOS 的 /var -> /private/var 软链统一规范为 /private/var，避免后续不跟软链校验误伤系统盘。"""
    p = Path(raw)
    if sys.platform == 'darwin' and len(p.parts) >= 3 and p.parts[0] == '/' and p.parts[1] == 'var' and p.parts[2] == 'folders':
        return Path('/private', *p.parts[1:])
    return p


def _validate_private_dir(
    path: Path,
    repo_root: Path,
    *,
    require_mode_0700: bool = False,
    allow_repo_inside: bool = False,
) -> tuple[os.stat_result, Path]:
    """校验目录为真实非软链目录、属主为当前用户、组/他人不可写、不在工作区或真实数据目录内。"""
    if not path.is_absolute():
        raise TestTempIsolationError(f'测试临时目录必须是绝对路径：{path}')
    try:
        lst = os.lstat(path)
    except OSError as exc:
        raise TestTempIsolationError(f'测试临时目录不可访问：{path} ({exc})') from exc
    if stat.S_ISLNK(lst.st_mode):
        raise TestTempIsolationError(f'拒绝使用软链接作为测试临时目录：{path}')
    if not stat.S_ISDIR(lst.st_mode):
        raise TestTempIsolationError(f'测试临时路径不是目录：{path}')

    resolved = path.resolve()
    repo_resolved = repo_root.resolve()
    if resolved.is_relative_to(repo_resolved) or (not allow_repo_inside and repo_resolved.is_relative_to(resolved)):
        raise TestTempIsolationError(f'拒绝将测试临时目录放在仓库工作区内或包含工作区：{path}')
    if _is_forbidden_real_data_dir(resolved):
        raise TestTempIsolationError(f'拒绝将测试临时目录放在真实数据或凭据目录内：{path}')

    uid = os.getuid()
    if lst.st_uid != uid:
        raise TestTempIsolationError(f'测试临时目录归属不符（uid={lst.st_uid} != {uid}）：{path}')
    mode = stat.S_IMODE(lst.st_mode)
    if require_mode_0700:
        if mode != 0o700:
            raise TestTempIsolationError(f'测试私有临时目录权限必须为 0700（实际 {oct(mode)}）：{path}')
    elif mode & 0o022:
        raise TestTempIsolationError(f'拒绝使用组或其他人可写的共享目录作为测试临时根目录（{oct(mode)}）：{path}')

    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        raise TestTempIsolationError(f'测试临时目录缺少读写执行权限：{path}')
    return lst, resolved


def _ensure_private_subdir(parent: Path, name: str, repo_root: Path) -> Path:
    """在已存在且可写的父目录下安全创建/复用 0700 私有子目录，绝不跟随软链。"""
    target = parent / name
    try:
        lst = os.lstat(target)
    except FileNotFoundError:
        try:
            target.mkdir(mode=0o700, exist_ok=False)
        except FileExistsError:
            lst = os.lstat(target)
        except OSError as exc:
            raise TestTempIsolationError(f'无法创建测试私有临时根目录 {target}：{exc}') from exc
        else:
            os.chmod(target, 0o700)
            _validate_private_dir(target, repo_root, require_mode_0700=True)
            return target
    except OSError as exc:
        raise TestTempIsolationError(f'无法检查测试临时目录 {target}：{exc}') from exc

    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
        raise TestTempIsolationError(f'测试临时根目录路径已被非目录或软链接占用：{target}')
    _validate_private_dir(target, repo_root, require_mode_0700=False)
    return target


def _external_volume_root(repo_root: Path) -> Path | None:
    """在 macOS 上若仓库位于外置卷 /Volumes/<vol>/... 下，返回该外置卷根路径。"""
    if sys.platform != 'darwin':
        return None
    resolved = repo_root.resolve()
    if len(resolved.parts) >= 3 and resolved.parts[0] == '/' and resolved.parts[1] == 'Volumes':
        vol = Path('/', 'Volumes', resolved.parts[2])
        try:
            st = os.lstat(vol)
            if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode) and os.access(vol, os.W_OK | os.X_OK):
                return vol
        except OSError:
            return None
    return None


def _select_base_dir(repo_root: Path) -> Path:
    """选择安全的测试临时根目录；Mini 优先外置盘，显式指定则不回落；不可用即停止。"""
    explicit = os.environ.get(ENV_TMP_BASE)
    if explicit is not None:
        raw = explicit.strip()
        if not raw:
            raise TestTempIsolationError(f'{ENV_TMP_BASE} 为空，已停止运行（不回落工作区或共享目录）')
        cand = _normalize_darwin_var_tmp(raw)
        _validate_private_dir(cand, repo_root, require_mode_0700=False)
        return cand

    reasons: list[str] = []

    # 1. Mini 外置盘优先（不硬编码具体卷名，动态取当前外置卷根）
    ext_vol = _external_volume_root(repo_root)
    if ext_vol is not None:
        try:
            agent_tmp = _ensure_private_subdir(ext_vol, '.agent-tmp', repo_root)
            return _ensure_private_subdir(agent_tmp, 'shiguang-hot-tests', repo_root)
        except TestTempIsolationError as exc:
            reasons.append(f'外置盘不可用: {exc}')

    # 2. 用户私有 TMPDIR（如 CI 的 /run/user/<uid>/shiguang-tests.XXXXXX 或 macOS DARWIN_USER_TEMP_DIR）
    tmpdir_env = (os.environ.get('TMPDIR') or '').strip()
    if not tmpdir_env and sys.platform == 'darwin':
        try:
            tmpdir_env = subprocess.check_output(['getconf', 'DARWIN_USER_TEMP_DIR'], text=True, timeout=5).strip()
        except (OSError, subprocess.SubprocessError):
            tmpdir_env = ''
    if tmpdir_env:
        cand = _normalize_darwin_var_tmp(tmpdir_env)
        try:
            _validate_private_dir(cand, repo_root, require_mode_0700=False)
            return _ensure_private_subdir(cand, 'shiguang-hot-tests', repo_root)
        except TestTempIsolationError as exc:
            reasons.append(f'TMPDIR 不可用: {exc}')
    else:
        reasons.append('未配置用户私有 TMPDIR')

    detail = '；'.join(reasons) if reasons else '未找到可用的私有临时根目录'
    raise TestTempIsolationError(
        f'无法安全创建测试私有临时目录，已停止运行（拒绝回落到工作区、真实数据或共享目录）：{detail}'
    )


def _write_sitecustomize(bootstrap_dir: Path, repo_root: Path) -> None:
    """在本次私有临时目录下生成子进程引导脚本，让测试启动的 Python 子进程自动沿用隔离路径。"""
    redirects_literal = repr(_MODULE_DEFAULT_REDIRECTS)
    repo_literal = repr(str(repo_root.resolve()))
    code = f"""# Auto-generated inside per-run private test temp dir; never tracked in repo.
import importlib.abc
import os
import sys
import tempfile
import types
from pathlib import Path

_RUN_ROOT_RAW = (os.environ.get({ENV_TMP_ROOT!r}) or '').strip()
if _RUN_ROOT_RAW:
    _RUN_ROOT = Path(_RUN_ROOT_RAW)
    _REPO_VAR = Path({repo_literal}) / 'var'
    _REDIRECT_MAP = {{}}
    for _m, _a, _r in {redirects_literal}:
        _REDIRECT_MAP.setdefault(_m, []).append((_a, _r))

    def _rewrite_func_defaults(fn, replaced):
        if not isinstance(fn, types.FunctionType) or not replaced:
            return
        defs = fn.__defaults__
        if defs:
            changed = False
            new_defs = []
            for val in defs:
                if isinstance(val, Path):
                    try:
                        mapped = replaced.get(val.resolve())
                    except OSError:
                        mapped = None
                    if mapped is not None:
                        new_defs.append(mapped)
                        changed = True
                        continue
                new_defs.append(val)
            if changed:
                fn.__defaults__ = tuple(new_defs)
        kwdefs = fn.__kwdefaults__
        if kwdefs:
            for k, val in list(kwdefs.items()):
                if isinstance(val, Path):
                    try:
                        mapped = replaced.get(val.resolve())
                    except OSError:
                        mapped = None
                    if mapped is not None:
                        kwdefs[k] = mapped

    def _redirect_module(name, mod):
        items = _REDIRECT_MAP.get(name)
        if not items or mod is None:
            return
        mod_roots = [_REPO_VAR]
        for root_attr in ('REPO_ROOT', 'ROOT'):
            r = getattr(mod, root_attr, None)
            if isinstance(r, Path):
                mod_roots.append(r.resolve() / 'var')
        mod_file = getattr(mod, '__file__', None)
        if mod_file:
            p = Path(mod_file).resolve()
            for parent in p.parents:
                if (parent / 'rebang').is_dir():
                    mod_roots.append(parent / 'var')
                    break
        replaced = {{}}
        for attr, rel in items:
            cur = getattr(mod, attr, None)
            if isinstance(cur, Path):
                try:
                    resolved_cur = cur.resolve()
                    if any(resolved_cur.is_relative_to(vroot) for vroot in mod_roots):
                        target = _RUN_ROOT / rel
                        setattr(mod, attr, target)
                        replaced[resolved_cur] = target
                except OSError:
                    pass
        if not replaced:
            return
        for obj in list(vars(mod).values()):
            if isinstance(obj, types.FunctionType):
                if getattr(obj, '__module__', None) == name:
                    _rewrite_func_defaults(obj, replaced)
            elif isinstance(obj, type) and getattr(obj, '__module__', None) == name:
                for member in list(obj.__dict__.values()):
                    if isinstance(member, types.FunctionType):
                        _rewrite_func_defaults(member, replaced)
                    elif isinstance(member, (staticmethod, classmethod)):
                        _rewrite_func_defaults(member.__func__, replaced)

    class _LoaderWrapper(importlib.abc.Loader):
        def __init__(self, inner, mod_name):
            self._inner = inner
            self._mod_name = mod_name

        def create_module(self, spec):
            fn = getattr(self._inner, 'create_module', None)
            return fn(spec) if callable(fn) else None

        def exec_module(self, module):
            self._inner.exec_module(module)
            _redirect_module(self._mod_name, module)

    class _RedirectFinder(importlib.abc.MetaPathFinder):
        def __init__(self):
            self._active = False

        def find_spec(self, fullname, path, target=None):
            if self._active or fullname not in _REDIRECT_MAP:
                return None
            self._active = True
            try:
                for finder in sys.meta_path:
                    if finder is self:
                        continue
                    find_spec = getattr(finder, 'find_spec', None)
                    if not callable(find_spec):
                        continue
                    spec = find_spec(fullname, path, target)
                    if spec is not None and spec.loader is not None:
                        spec.loader = _LoaderWrapper(spec.loader, fullname)
                        return spec
            finally:
                self._active = False
            return None

    _tmp_sub = str(_RUN_ROOT / 'tmp')
    os.environ.setdefault('TMPDIR', _tmp_sub)
    os.environ.setdefault('TEMP', _tmp_sub)
    os.environ.setdefault('TMP', _tmp_sub)
    os.environ.setdefault('REBANG_TRANSLATE_CACHE', str(_RUN_ROOT / 'var/rebang/translate/cache.json'))
    os.environ.setdefault('REBANG_X_DUMP', str(_RUN_ROOT / 'var/rebang/x-dump'))
    os.environ.setdefault('REBANG_WEIBO_OUTPUT', str(_RUN_ROOT / 'var/rebang/weibo-crawler'))
    tempfile.tempdir = None
    for _mod_name in list(_REDIRECT_MAP):
        if _mod_name in sys.modules:
            _redirect_module(_mod_name, sys.modules[_mod_name])
    if not any(isinstance(f, _RedirectFinder) for f in sys.meta_path):
        sys.meta_path.insert(0, _RedirectFinder())
"""
    (bootstrap_dir / 'sitecustomize.py').write_text(code, encoding='utf-8')


def _rewrite_func_defaults(fn: Any, replaced: dict[Path, Path]) -> None:
    if not isinstance(fn, types.FunctionType) or not replaced:
        return
    defs = fn.__defaults__
    if defs:
        changed = False
        new_defs = []
        for val in defs:
            if isinstance(val, Path):
                try:
                    mapped = replaced.get(val.resolve())
                except OSError:
                    mapped = None
                if mapped is not None:
                    new_defs.append(mapped)
                    changed = True
                    continue
            new_defs.append(val)
        if changed:
            fn.__defaults__ = tuple(new_defs)
    kwdefs = fn.__kwdefaults__
    if kwdefs:
        for k, val in list(kwdefs.items()):
            if isinstance(val, Path):
                try:
                    mapped = replaced.get(val.resolve())
                except OSError:
                    mapped = None
                if mapped is not None:
                    kwdefs[k] = mapped


def _redirect_module_attrs(mod_name: str, mod: Any, run_root: Path, repo_var: Path) -> None:
    items = _REDIRECT_MAP.get(mod_name)
    if not items or mod is None:
        return
    mod_roots = [repo_var]
    for root_attr in ('REPO_ROOT', 'ROOT'):
        r = getattr(mod, root_attr, None)
        if isinstance(r, Path):
            mod_roots.append(r.resolve() / 'var')
    mod_file = getattr(mod, '__file__', None)
    if mod_file:
        p = Path(mod_file).resolve()
        for parent in p.parents:
            if (parent / 'rebang').is_dir():
                mod_roots.append(parent / 'var')
                break
    replaced: dict[Path, Path] = {}
    for attr, rel in items:
        cur = getattr(mod, attr, None)
        if isinstance(cur, Path):
            try:
                resolved_cur = cur.resolve()
                if any(resolved_cur.is_relative_to(vroot) for vroot in mod_roots):
                    target = run_root / rel
                    setattr(mod, attr, target)
                    replaced[resolved_cur] = target
            except OSError:
                pass
    if not replaced:
        return
    for obj in list(vars(mod).values()):
        if isinstance(obj, types.FunctionType):
            if getattr(obj, '__module__', None) == mod_name:
                _rewrite_func_defaults(obj, replaced)
        elif isinstance(obj, type) and getattr(obj, '__module__', None) == mod_name:
            for member in list(obj.__dict__.values()):
                if isinstance(member, types.FunctionType):
                    _rewrite_func_defaults(member, replaced)
                elif isinstance(member, (staticmethod, classmethod)):
                    _rewrite_func_defaults(member.__func__, replaced)


class _InProcessLoaderWrapper(importlib.abc.Loader):
    def __init__(self, inner: Any, mod_name: str, run_root: Path, repo_var: Path):
        self._inner = inner
        self._mod_name = mod_name
        self._run_root = run_root
        self._repo_var = repo_var

    def create_module(self, spec: Any) -> Any:
        fn = getattr(self._inner, 'create_module', None)
        return fn(spec) if callable(fn) else None

    def exec_module(self, module: Any) -> None:
        self._inner.exec_module(module)
        _redirect_module_attrs(self._mod_name, module, self._run_root, self._repo_var)


class _InProcessRedirectFinder(importlib.abc.MetaPathFinder):
    def __init__(self, run_root: Path, repo_var: Path):
        self._run_root = run_root
        self._repo_var = repo_var
        self._active = False

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        if self._active or fullname not in _REDIRECT_MAP:
            return None
        self._active = True
        try:
            for finder in sys.meta_path:
                if finder is self:
                    continue
                find_spec = getattr(finder, 'find_spec', None)
                if not callable(find_spec):
                    continue
                spec = find_spec(fullname, path, target)
                if spec is not None and spec.loader is not None:
                    spec.loader = _InProcessLoaderWrapper(spec.loader, fullname, self._run_root, self._repo_var)
                    return spec
        finally:
            self._active = False
        return None


_TRACKED_CHILDREN: weakref.WeakSet[Any] = weakref.WeakSet()
_ORIGINAL_POPEN = subprocess.Popen
_POPEN_WRAPPED = False


def _install_popen_tracker() -> None:
    global _POPEN_WRAPPED
    if _POPEN_WRAPPED:
        return

    class _TrackedPopen(_ORIGINAL_POPEN):  # type: ignore[misc,valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            _TRACKED_CHILDREN.add(self)

    subprocess.Popen = _TrackedPopen  # type: ignore[misc]
    _POPEN_WRAPPED = True


def _wait_tracked_children(timeout_sec: float = 5.0) -> list[int]:
    """清理临时目录前，等待本会话追踪的活跃子进程退出。返回仍未退出的 pid 列表。"""
    deadline = time.monotonic() + timeout_sec
    still_alive: list[int] = []
    for proc in list(_TRACKED_CHILDREN):
        try:
            if proc.poll() is not None:
                continue
            remaining = max(0.05, deadline - time.monotonic())
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            pid = getattr(proc, 'pid', -1)
            if isinstance(pid, int) and pid > 0:
                still_alive.append(pid)
        except OSError:
            continue
    return still_alive


def _rmtree_dirfd_nofollow(parent_fd: int, name: str, expected_dev: int) -> None:
    """基于 dir_fd + O_NOFOLLOW 递归清理子目录：不跟随软链接、不跨挂载点。"""
    lst = os.lstat(name, dir_fd=parent_fd)
    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
        os.unlink(name, dir_fd=parent_fd)
        return
    if lst.st_dev != expected_dev:
        raise OSError(f'refusing to cross filesystem boundary during cleanup: {name}')

    dir_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        fst = os.fstat(dir_fd)
        if fst.st_dev != expected_dev:
            raise OSError(f'filesystem boundary changed while opening {name}')
        # listdir on fd is supported on POSIX (macOS + Linux Python 3.11)
        for entry in os.listdir(dir_fd):
            est = os.lstat(entry, dir_fd=dir_fd)
            if stat.S_ISLNK(est.st_mode) or not stat.S_ISDIR(est.st_mode):
                os.unlink(entry, dir_fd=dir_fd)
            else:
                _rmtree_dirfd_nofollow(dir_fd, entry, expected_dev)
    finally:
        os.close(dir_fd)
    os.rmdir(name, dir_fd=parent_fd)


class TestTempSession:
    """单次测试运行的私有临时目录生命周期与身份凭证。"""

    def __init__(
        self,
        *,
        repo_root: Path,
        base_dir: Path,
        run_dir: Path,
        owns_dir: bool,
        token: str,
        pid: int,
        base_dev: int,
        base_ino: int,
        dir_dev: int,
        dir_ino: int,
        dir_uid: int,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.base_dir = base_dir
        self.run_dir = run_dir
        self.owns_dir = owns_dir
        self.token = token
        self.pid = pid
        self.base_dev = base_dev
        self.base_ino = base_ino
        self.dir_dev = dir_dev
        self.dir_ino = dir_ino
        self.dir_uid = dir_uid
        self.cleaned = False
        self.cleanup_warning: str | None = None
        self._finder: _InProcessRedirectFinder | None = None

    @property
    def tmp_dir(self) -> Path:
        return self.run_dir / 'tmp'

    @property
    def pytest_cache_dir(self) -> Path:
        return self.run_dir / 'pytest-cache'

    @property
    def pytest_basetemp_dir(self) -> Path:
        return self.run_dir / 'pytest-basetemp'

    @property
    def bootstrap_dir(self) -> Path:
        return self.run_dir / 'pybootstrap'

    def activate(self) -> None:
        """设置测试环境变量、子进程引导脚本与本进程默认路径重定向。"""
        _install_popen_tracker()
        for sub in (
            'tmp',
            'pytest-cache',
            'pytest-basetemp',
            'pybootstrap',
            'var/rebang/archive',
            'var/rebang/translate',
            'var/rebang/cache',
            'var/rebang/hotsearch-archive',
            'var/rebang/brief-archive',
            'var/rebang/brief-state',
            'var/rebang/learn-map',
            'var/rebang/learn-map-private',
            'var/rebang/media',
            'var/rebang/logs',
            'var/rebang/weibo-crawler',
            'var/rebang/x-dump',
            'var/rebang/events-shadow',
            'var/rebang/reports',
            'var/rebang/longform-points',
        ):
            (self.run_dir / sub).mkdir(parents=True, exist_ok=True)

        if self.owns_dir or not (self.bootstrap_dir / 'sitecustomize.py').is_file():
            _write_sitecustomize(self.bootstrap_dir, self.repo_root)

        os.environ[ENV_TMP_ROOT] = str(self.run_dir)
        os.environ['TMPDIR'] = str(self.tmp_dir)
        os.environ['TEMP'] = str(self.tmp_dir)
        os.environ['TMP'] = str(self.tmp_dir)
        os.environ['REBANG_TRANSLATE_CACHE'] = str(self.run_dir / 'var/rebang/translate/cache.json')
        os.environ['REBANG_X_DUMP'] = str(self.run_dir / 'var/rebang/x-dump')
        os.environ['REBANG_WEIBO_OUTPUT'] = str(self.run_dir / 'var/rebang/weibo-crawler')
        tempfile.tempdir = None

        boot_str = str(self.bootstrap_dir)
        existing_py = os.environ.get('PYTHONPATH', '')
        parts = [p for p in existing_py.split(os.pathsep) if p] if existing_py else []
        if boot_str not in parts:
            parts.insert(0, boot_str)
            os.environ['PYTHONPATH'] = os.pathsep.join(parts)

        repo_var = self.repo_root / 'var'
        for mod_name in list(_REDIRECT_MAP):
            if mod_name in sys.modules:
                _redirect_module_attrs(mod_name, sys.modules[mod_name], self.run_dir, repo_var)
        if self._finder is None:
            self._finder = _InProcessRedirectFinder(self.run_dir, repo_var)
            sys.meta_path.insert(0, self._finder)

    def _report_preserved(self, reason: str) -> None:
        self.cleanup_warning = reason
        try:
            sys.stderr.write(f'[test-tmp-isolation] 保留临时目录未清理（{self.run_dir}）：{reason}\n')
            sys.stderr.flush()
        except OSError:
            pass

    def verify_and_cleanup(self, *, wait_children: bool = True) -> bool:
        """核对目录身份并安全删除本次自建临时目录。返回 True 表示已删或无需删除，False 表示保留并报告。"""
        if self.cleaned:
            return self.cleanup_warning is None
        self.cleaned = True

        if not self.owns_dir:
            return True

        if wait_children:
            alive = _wait_tracked_children(timeout_sec=5.0)
            if alive:
                self._report_preserved(f'存在未退出的子进程 {alive}，拒绝在子进程活跃期间删除')
                return False

        # 1. 路径边界核对：必须在原始 base_dir 下，且绝不在仓库工作区内
        try:
            if self.run_dir.parent != self.base_dir:
                self._report_preserved('路径越界（父目录不匹配）')
                return False
            if _is_inside_or_contains(self.run_dir.resolve(strict=False), self.repo_root):
                self._report_preserved('路径落入仓库工作区内，拒绝删除')
                return False
        except OSError as exc:
            self._report_preserved(f'路径核对失败：{exc}')
            return False

        # 2. 用 O_NOFOLLOW 打开 base_dir 并核对设备/inode
        try:
            base_fd = os.open(self.base_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            self._report_preserved(f'无法安全打开临时父目录（可能被替换为软链接或不可访问）：{exc}')
            return False

        try:
            bst = os.fstat(base_fd)
            if (bst.st_dev, bst.st_ino) != (self.base_dev, self.base_ino):
                self._report_preserved('临时父目录身份已变化（dev/ino 不匹配），拒绝清理')
                return False

            # 3. 核对目标目录本身非软链且身份一致
            try:
                rlst = os.lstat(self.run_dir.name, dir_fd=base_fd)
            except FileNotFoundError:
                return True
            if stat.S_ISLNK(rlst.st_mode) or not stat.S_ISDIR(rlst.st_mode):
                self._report_preserved('临时目录路径已被替换为软链接或非目录，保留并停止删除')
                return False
            if (rlst.st_dev, rlst.st_ino, rlst.st_uid) != (self.dir_dev, self.dir_ino, self.dir_uid):
                self._report_preserved('临时目录身份/归属变化（dev/ino/uid 不匹配），保留并停止删除')
                return False

            run_fd = os.open(self.run_dir.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base_fd)
            try:
                rfst = os.fstat(run_fd)
                if (rfst.st_dev, rfst.st_ino, rfst.st_uid) != (self.dir_dev, self.dir_ino, self.dir_uid):
                    self._report_preserved('打开后临时目录身份不一致，保留并停止删除')
                    return False

                # 4. 核对标记文件非软链且 token / pid / dev / ino 匹配
                try:
                    m_fd = os.open(OWNER_MARKER, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=run_fd)
                except OSError as exc:
                    self._report_preserved(f'缺少或无法安全读取归属标记文件：{exc}')
                    return False
                try:
                    mst = os.fstat(m_fd)
                    if not stat.S_ISREG(mst.st_mode) or mst.st_uid != self.dir_uid:
                        self._report_preserved('归属标记文件类型或属主异常，保留并停止删除')
                        return False
                    with os.fdopen(m_fd, 'rb') as fp:
                        marker = json.loads(fp.read().decode('utf-8'))
                except (OSError, ValueError, UnicodeDecodeError) as exc:
                    self._report_preserved(f'归属标记文件校验失败：{exc}')
                    return False

                if (
                    not isinstance(marker, dict)
                    or marker.get('token') != self.token
                    or marker.get('pid') != self.pid
                    or marker.get('dir_dev') != self.dir_dev
                    or marker.get('dir_ino') != self.dir_ino
                ):
                    self._report_preserved('归属标记内容不匹配（可能被替换或属其他运行），保留并停止删除')
                    return False
            finally:
                os.close(run_fd)

            # 5. 安全递归删除本次自建目录（不跟软链、不跨挂载点、绝不动父目录或其他兄弟目录）
            _rmtree_dirfd_nofollow(base_fd, self.run_dir.name, self.dir_dev)
            return True
        except OSError as exc:
            self._report_preserved(f'清理过程中遇到文件系统错误：{exc}')
            return False
        finally:
            os.close(base_fd)


def create_or_attach_session(repo_root: Path = REPO_ROOT) -> TestTempSession:
    """若子进程继承了合法 SHIGUANG_TEST_TMP_ROOT 则沿用，否则安全新建本次运行的私有临时目录。"""
    repo_resolved = repo_root.resolve()
    inherited = (os.environ.get(ENV_TMP_ROOT) or '').strip()
    if inherited:
        run_dir = _normalize_darwin_var_tmp(inherited)
        lst, _ = _validate_private_dir(run_dir, repo_resolved, require_mode_0700=True, allow_repo_inside=True)
        base_dir = run_dir.parent
        bst = os.lstat(base_dir)
        run_fd = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fst = os.fstat(run_fd)
            m_fd = os.open(OWNER_MARKER, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=run_fd)
            mst = os.fstat(m_fd)
            if not stat.S_ISREG(mst.st_mode) or mst.st_uid != os.getuid():
                os.close(m_fd)
                raise TestTempIsolationError(f'继承的测试临时目录归属标记异常：{run_dir}')
            with os.fdopen(m_fd, 'rb') as fp:
                marker = json.loads(fp.read().decode('utf-8'))
            if (
                not isinstance(marker, dict)
                or marker.get('dir_dev') != fst.st_dev
                or marker.get('dir_ino') != fst.st_ino
                or not isinstance(marker.get('token'), str)
                or not marker['token']
            ):
                raise TestTempIsolationError(f'继承的测试临时目录身份核验失败：{run_dir}')
        except TestTempIsolationError:
            raise
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise TestTempIsolationError(f'继承的测试临时目录不可用：{run_dir} ({exc})') from exc
        finally:
            os.close(run_fd)

        session = TestTempSession(
            repo_root=repo_resolved,
            base_dir=base_dir,
            run_dir=run_dir,
            owns_dir=False,
            token=marker['token'],
            pid=int(marker.get('pid') or 0),
            base_dev=bst.st_dev,
            base_ino=bst.st_ino,
            dir_dev=lst.st_dev,
            dir_ino=lst.st_ino,
            dir_uid=lst.st_uid,
        )
        session.activate()
        return session

    base_dir = _select_base_dir(repo_resolved)
    base_fd = os.open(base_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        bst = os.fstat(base_fd)
        raw_dir = tempfile.mkdtemp(prefix=f'run-{os.getpid()}-', dir=str(base_dir))
        run_dir = Path(raw_dir)
        os.chmod(run_dir, 0o700)
        run_fd = os.open(run_dir.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base_fd)
        try:
            fst = os.fstat(run_fd)
            if fst.st_uid != os.getuid() or stat.S_IMODE(fst.st_mode) != 0o700:
                raise TestTempIsolationError(f'新建测试私有临时目录权限或属主异常：{run_dir}')
            token = secrets.token_hex(16)
            marker_payload = json.dumps(
                {
                    'version': 1,
                    'token': token,
                    'pid': os.getpid(),
                    'base_dev': bst.st_dev,
                    'base_ino': bst.st_ino,
                    'dir_dev': fst.st_dev,
                    'dir_ino': fst.st_ino,
                },
                sort_keys=True,
            ).encode('utf-8')
            m_fd = os.open(
                OWNER_MARKER,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=run_fd,
            )
            with os.fdopen(m_fd, 'wb') as fp:
                fp.write(marker_payload)
        finally:
            os.close(run_fd)
    except TestTempIsolationError:
        raise
    except OSError as exc:
        raise TestTempIsolationError(f'创建测试私有临时目录失败：{exc}') from exc
    finally:
        os.close(base_fd)

    session = TestTempSession(
        repo_root=repo_resolved,
        base_dir=base_dir,
        run_dir=run_dir,
        owns_dir=True,
        token=token,
        pid=os.getpid(),
        base_dev=bst.st_dev,
        base_ino=bst.st_ino,
        dir_dev=fst.st_dev,
        dir_ino=fst.st_ino,
        dir_uid=fst.st_uid,
    )
    session.activate()
    return session


_SESSION: TestTempSession | None = None
_HANDLERS_INSTALLED = False


def _install_cleanup_handlers(session: TestTempSession) -> None:
    global _HANDLERS_INSTALLED
    if _HANDLERS_INSTALLED:
        return
    _HANDLERS_INSTALLED = True

    atexit.register(session.verify_and_cleanup)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            prev = signal.getsignal(sig)
        except (ValueError, OSError):
            continue

        def _make_handler(signum: int, previous: Any):
            def _handler(received_sig: int, frame: Any) -> None:
                if previous is signal.SIG_IGN:
                    return
                if callable(previous):
                    # 例如 SIGINT 的 default_int_handler 会抛 KeyboardInterrupt，交由正常 teardown、
                    # pytest_unconfigure 与 atexit 在全部收尾写入完成后统一清理，避免缓存回写残留。
                    previous(received_sig, frame)
                    return
                try:
                    session.verify_and_cleanup(wait_children=True)
                finally:
                    signal.signal(signum, signal.SIG_DFL)
                    os.kill(os.getpid(), signum)

            return _handler

        try:
            signal.signal(sig, _make_handler(sig, prev))
        except (ValueError, OSError):
            continue


def ensure_session_isolation(repo_root: Path = REPO_ROOT) -> TestTempSession:
    """幂等入口：为当前测试进程建立或沿用私有临时目录隔离，并挂载退出与中断清理。"""
    global _SESSION
    if _SESSION is None:
        _SESSION = create_or_attach_session(repo_root)
        _install_cleanup_handlers(_SESSION)
    return _SESSION


def get_active_session() -> TestTempSession | None:
    return _SESSION


def snapshot_workspace_var(repo_root: Path = REPO_ROOT) -> dict[str, tuple[Any, ...]] | None:
    """只读快照工作区 var/ 的精确状态（不跟随软链）；var/ 不存在返回 None。"""
    var_dir = repo_root / 'var'
    try:
        top = os.lstat(var_dir)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return {'<error>': ('error', str(exc))}

    snap: dict[str, tuple[Any, ...]] = {}
    if stat.S_ISLNK(top.st_mode):
        snap['.'] = ('symlink', os.readlink(var_dir))
        return snap
    if not stat.S_ISDIR(top.st_mode):
        snap['.'] = ('other', stat.S_IFMT(top.st_mode), stat.S_IMODE(top.st_mode))
        return snap
    snap['.'] = ('dir', stat.S_IMODE(top.st_mode))

    stack: list[tuple[Path, str]] = [(var_dir, '')]
    while stack:
        cur_dir, rel_prefix = stack.pop()
        try:
            entries = sorted(os.listdir(cur_dir))
        except OSError as exc:
            snap[rel_prefix or '.'] = ('dir-error', str(exc))
            continue
        for name in entries:
            child = cur_dir / name
            rel = f'{rel_prefix}/{name}' if rel_prefix else name
            try:
                st = os.lstat(child)
            except OSError as exc:
                snap[rel] = ('stat-error', str(exc))
                continue
            if stat.S_ISLNK(st.st_mode):
                snap[rel] = ('symlink', os.readlink(child))
            elif stat.S_ISDIR(st.st_mode):
                snap[rel] = ('dir', stat.S_IMODE(st.st_mode))
                stack.append((child, rel))
            elif stat.S_ISREG(st.st_mode):
                try:
                    with child.open('rb') as fp:
                        digest = hashlib.file_digest(fp, 'sha256').hexdigest()
                except OSError as exc:
                    snap[rel] = ('read-error', str(exc))
                else:
                    snap[rel] = ('file', digest, stat.S_IMODE(st.st_mode))
            else:
                snap[rel] = ('other', stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode))
    return snap
