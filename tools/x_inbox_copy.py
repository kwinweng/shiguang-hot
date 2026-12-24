#!/usr/bin/env python3
"""Optional helper to mirror X inbox packages from the internal-disk stage to another directory.

    x_inbox_copy.py STAGE DEST [--dry-run]

Invoked only when tools/x_inbox_pull.sh is manually given --dest DIR. Default
launchd runs and the :05 publisher stay strictly on the internal-disk stage
(~/projects/shiguang-news-publish/x-inbox-stage) and never access external
volumes (avoiding macOS TCC prompts).

Never overwrites and never deletes in DEST: each package goes to a dot-prefixed
temp file (ignored by the reader) and is published with link(), which fails if
the name exists. DEST missing or a symlink -> skip, exit 0.
Exit 1 if any package could not be copied.
"""
import os
import re
import stat
import sys

NAME_RE = re.compile(r'x-posts-[0-9]{8}T[0-9]{2}00Z\.json')
MAX_BYTES = 5 * 1024 * 1024


def _read(stage_fd, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=stage_fd)
    with os.fdopen(fd, 'rb') as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('not a bounded regular file')
        data = src.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or not data:
        raise ValueError('empty or oversized')
    return data, info


def _publish(dest_fd, name, data, info):
    """Return True if stored, False if the name already existed."""
    tmp = f'.{name}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dest_fd)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as out:
            out.write(data)
        os.fchmod(fd, 0o644)
        os.utime(fd, ns=(info.st_atime_ns, info.st_mtime_ns))
        os.fsync(fd)
        try:
            os.link(tmp, name, src_dir_fd=dest_fd, dst_dir_fd=dest_fd, follow_symlinks=False)
        except FileExistsError:
            return False
        return True
    finally:
        os.close(fd)
        try:
            os.unlink(tmp, dir_fd=dest_fd)
        except FileNotFoundError:
            pass


def main(argv):
    args = [a for a in argv[1:] if a != '--dry-run']
    dry = len(args) != len(argv) - 1
    if len(args) != 2:
        print('usage: x_inbox_copy.py STAGE DEST [--dry-run]', file=sys.stderr)
        return 2
    stage, dest = args
    if not os.path.isdir(dest) or os.path.islink(dest):
        print(f'skip: destination missing or a symlink: {dest}', file=sys.stderr)
        return 0
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    stage_fd = os.open(stage, flags)
    dest_fd = os.open(dest, flags)
    try:
        present = set(os.listdir(dest_fd))
        new = failed = 0
        for name in sorted(os.listdir(stage_fd)):
            if not NAME_RE.fullmatch(name) or name in present:
                continue
            if dry:
                print(f'would copy {name}')
                new += 1
                continue
            try:
                data, info = _read(stage_fd, name)
                if _publish(dest_fd, name, data, info):
                    new += 1
            except (OSError, ValueError) as exc:
                failed += 1
                print(f'copy failed: {name}: {type(exc).__name__}', file=sys.stderr)
        if new and not dry:
            os.fsync(dest_fd)
        total = sum(1 for n in os.listdir(dest_fd) if NAME_RE.fullmatch(n))
    finally:
        os.close(stage_fd)
        os.close(dest_fd)
    print(f'new={new} failed={failed} total={total}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
