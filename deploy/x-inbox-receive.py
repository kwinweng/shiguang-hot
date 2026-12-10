#!/usr/bin/python3 -IS
"""SSH forced-command receiver for X inbox packages (runs on DO as user xinbox).

authorized_keys line (one per writer key):
  restrict,command="/usr/local/libexec/x-inbox-receive /srv/shiguang-data/x-inbox" ssh-ed25519 AAAA... comment
Client:
  ssh -i KEY xinbox@HOST "x-posts-YYYYMMDDTHH00Z.json <sha256>" < package.json

SSH_ORIGINAL_COMMAND is split on single spaces only (never by a shell) and must
give exactly two fields. Exit codes:
  0 OK <sha256>   stored atomically (never overwrites)
  2 BAD_ARGS / BAD_NAME / BAD_SHA
  3 EXISTS        a package with this name already exists; nothing changed
  4 SHA_MISMATCH  body did not match the expected sha256; nothing stored
  5 TOO_LARGE     body over 5 MiB; nothing stored
  6 EMPTY         empty body; nothing stored
  1 internal error (misconfiguration, disk full, ...); nothing stored
"""
import hashlib
import os
import re
import sys

MAX_BYTES = 5 * 1024 * 1024
NAME_RE = re.compile(r'x-posts-[0-9]{8}T[0-9]{2}00Z\.json')
SHA_RE = re.compile(r'[0-9a-f]{64}')
CHUNK = 64 * 1024


def _fail(code, message):
    sys.stderr.write(message + '\n')
    return code


def _receive(dfd, name, expected):
    tmp = f'.{name}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    try:
        digest = hashlib.sha256()
        total = 0
        stdin = sys.stdin.buffer
        with os.fdopen(fd, 'wb', closefd=False) as out:
            while True:
                chunk = stdin.read(CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    return _fail(5, 'TOO_LARGE')
                digest.update(chunk)
                out.write(chunk)
        if total == 0:
            return _fail(6, 'EMPTY')
        if digest.hexdigest() != expected:
            return _fail(4, 'SHA_MISMATCH')
        os.fchmod(fd, 0o444)
        os.fsync(fd)
        try:
            # link() never replaces an existing name, so this is the atomic no-overwrite publish.
            os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
        except FileExistsError:
            print('EXISTS')
            return 3
        os.fsync(dfd)
        print(f'OK {expected}')
        return 0
    finally:
        os.close(fd)
        try:
            os.unlink(tmp, dir_fd=dfd)
        except FileNotFoundError:
            pass


def main(argv):
    if len(argv) != 2 or not os.path.isabs(argv[1]):
        return _fail(1, 'MISCONFIGURED')
    parts = os.environ.get('SSH_ORIGINAL_COMMAND', '').split(' ')
    if len(parts) != 2:
        return _fail(2, 'BAD_ARGS')
    name, expected = parts
    if not NAME_RE.fullmatch(name):
        return _fail(2, 'BAD_NAME')
    if not SHA_RE.fullmatch(expected):
        return _fail(2, 'BAD_SHA')
    os.umask(0o027)
    dfd = os.open(argv[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        return _receive(dfd, name, expected)
    finally:
        os.close(dfd)


if __name__ == '__main__':
    sys.exit(main(sys.argv))
