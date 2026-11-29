"""浏览器留档的路径规则，截图写入和 pytest 守卫共用。"""
import os
import stat
from contextlib import ExitStack
from pathlib import PurePosixPath

EVIDENCE_ENV = 'REBANG_EVIDENCE_DIR'
EVIDENCE_DIR = PurePosixPath('docs/rebang-v1/evidence/history-favorites-search')
SCREENSHOTS = frozenset({
    '01-favorites-after-save.png',
    '02-favorites-after-reload.png',
    '03-search-hit.png',
})


def refresh_directory(root):
    value = os.environ.get(EVIDENCE_ENV)
    if not value:
        return None
    if PurePosixPath(value) != EVIDENCE_DIR:
        raise ValueError(f'{EVIDENCE_ENV} 只接受 {EVIDENCE_DIR}')
    directory = root
    for part in EVIDENCE_DIR.parts:
        directory = directory / part
        if directory.is_symlink():
            raise ValueError(f'{EVIDENCE_ENV} 的目录不能经过软链接：{directory}')
    return directory


def screenshot_path(directory, name):
    if name not in SCREENSHOTS:
        raise ValueError(f'未知留档截图：{name}')
    path = directory / name
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError(f'{EVIDENCE_ENV} 需要普通文件：{path}')
    return path


def refresh_screenshot(root, name, data):
    """只改已有普通文件的内容；逐级打开目录，不把路径交给浏览器写。"""
    directory = refresh_directory(root)
    if directory is None:
        raise ValueError(f'未启用 {EVIDENCE_ENV}')
    path = screenshot_path(directory, name)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(root, flags)
        stack.callback(os.close, fd)
        opened = [(root, fd)]
        current = root
        for part in EVIDENCE_DIR.parts:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            current = current / part
            opened.append((current, fd))
        file_fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        stack.callback(os.close, file_fd)
        opened.append((path, file_fd))
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f'{EVIDENCE_ENV} 需要普通文件：{path}')
        # 打开后目录可能被移走：写前核对每一级句柄仍是仓库里那条字面路径。
        _require_same_chain(opened, path)
        original = os.pread(file_fd, info.st_size + 1, 0)
        _overwrite(file_fd, data)
        try:
            _require_same_chain(opened, path)
        except ValueError:
            # 写的过程中被移走：把原内容写回，再报错。
            _overwrite(file_fd, original)
            raise
    return path


def _overwrite(fd, data):
    os.pwrite(fd, data, 0)
    os.ftruncate(fd, len(data))


def _require_same_chain(opened, path):
    for literal, fd in opened:
        try:
            now = os.lstat(literal)
        except OSError:
            now = None
        held = os.fstat(fd)
        if now is None or (now.st_dev, now.st_ino) != (held.st_dev, held.st_ino):
            raise ValueError(f'{EVIDENCE_ENV} 的路径在写入时被替换：{path}')
