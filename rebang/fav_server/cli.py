"""CLI entry point for the single-user favorites vault backend (item:925).

Subcommands:
  passwd   Set or rotate the single owner password in owner.json (0700 dir / 0600 file).
  init-db  Initialize the SQLite database (DELETE mode, FULL sync, FK ON).
  serve    Start the HTTP API server on a Unix Domain Socket (default) or loopback TCP.
"""
from __future__ import annotations

import argparse
import getpass
import signal
import sys
from pathlib import Path

from .auth import write_owner_file
from .config import (
    DEFAULT_ALLOWED_ORIGINS,
    DEFAULT_COOKIE_NAME,
    DEFAULT_DB_CAP_BYTES,
    DEFAULT_MAX_MEDIA_TOTAL_BYTES,
    DEFAULT_PBKDF2_ITERATIONS,
    DEFAULT_SOCKET_MODE,
    DEFAULT_STATIC_RESERVE_BYTES,
    MIN_PASSWORD_LENGTH,
    FavConfig,
)
from .db import FavDatabase, verify_private_storage_permissions
from .http_app import FavApplication, make_tcp_server, make_unix_server

DEFAULT_UNIX_SOCKET = '/run/shiguang-fav/api.sock'
DEFAULT_DB_PATH = '/srv/shiguang-fav/db/favorites.sqlite3'
DEFAULT_AUTH_PATH = '/srv/shiguang-fav/auth/owner.json'
DEFAULT_SITE_ROOT = '/var/www/news.kwinweng.com'
DEFAULT_SITE_PREV_ROOT = '/var/www/news.kwinweng.com.news-sync-previous'


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python3 -m rebang.fav_server',
        description='拾光资讯单用户持久收藏私库后端（L1，Python 3.10 纯标准库）',
    )
    sub = parser.add_subparsers(dest='cmd', required=True)

    pw = sub.add_parser('passwd', help='设置或更新单人密码（owner.json 0600）')
    pw.add_argument('--auth-path', type=Path, default=Path(DEFAULT_AUTH_PATH))
    pw.add_argument('--db-path', type=Path, default=None, help='可选：改密后同时撤销已有全部会话')
    pw.add_argument('--password-stdin', action='store_true', help='从标准输入读取单行密码（禁打印日志）')
    pw.add_argument('--iterations', type=int, default=DEFAULT_PBKDF2_ITERATIONS)

    init_db = sub.add_parser('init-db', help='初始化 DELETE 模式 SQLite 数据库')
    init_db.add_argument('--db-path', type=Path, default=Path(DEFAULT_DB_PATH))
    init_db.add_argument('--auth-path', type=Path, default=Path(DEFAULT_AUTH_PATH))
    init_db.add_argument('--site-root', type=Path, default=Path(DEFAULT_SITE_ROOT))
    init_db.add_argument('--no-enforce-permissions', action='store_true')

    sv = sub.add_parser('serve', help='启动私库 HTTP 服务（默认监听 Unix Domain Socket）')
    sv.add_argument('--unix-socket', type=Path, default=Path(DEFAULT_UNIX_SOCKET))
    sv.add_argument('--tcp-host', default=None, help='改用本地回环 TCP（如 127.0.0.1），禁用 Unix Socket')
    sv.add_argument('--tcp-port', type=int, default=0)
    sv.add_argument('--db-path', type=Path, default=Path(DEFAULT_DB_PATH))
    sv.add_argument('--auth-path', type=Path, default=Path(DEFAULT_AUTH_PATH))
    sv.add_argument('--site-root', type=Path, default=Path(DEFAULT_SITE_ROOT))
    sv.add_argument('--site-prev-root', type=Path, default=Path(DEFAULT_SITE_PREV_ROOT))
    sv.add_argument('--allowed-origin', action='append', dest='allowed_origins', default=None)
    sv.add_argument('--cookie-name', default=DEFAULT_COOKIE_NAME)
    sv.add_argument('--insecure-cookie', action='store_true', help='仅限本机回环 HTTP 测试使用')
    sv.add_argument('--no-enforce-permissions', action='store_true', help='仅限本机测试使用')
    sv.add_argument('--static-reserve-bytes', type=int, default=DEFAULT_STATIC_RESERVE_BYTES)
    sv.add_argument('--db-cap-bytes', type=int, default=DEFAULT_DB_CAP_BYTES)
    sv.add_argument('--max-media-total-bytes', type=int, default=DEFAULT_MAX_MEDIA_TOTAL_BYTES)
    sv.add_argument('--socket-mode', type=lambda s: int(s, 8), default=DEFAULT_SOCKET_MODE)
    return parser


def _cmd_passwd(args: argparse.Namespace) -> int:
    if args.password_stdin:
        password = sys.stdin.readline().rstrip('\r\n')
    else:
        first = getpass.getpass('新密码：')
        second = getpass.getpass('再输一次：')
        if first != second:
            print('两次输入不一致', file=sys.stderr)
            return 2
        password = first

    if len(password) < MIN_PASSWORD_LENGTH:
        print(f'密码至少 {MIN_PASSWORD_LENGTH} 位', file=sys.stderr)
        return 2

    write_owner_file(args.auth_path, password, iterations=args.iterations)
    revoked = 0
    if args.db_path is not None and args.db_path.is_file():
        cfg = FavConfig(
            db_path=args.db_path,
            auth_path=args.auth_path,
            site_root=Path(DEFAULT_SITE_ROOT),
            enforce_permissions=False,
        )
        from .auth import AuthManager
        db = FavDatabase(cfg)
        auth = AuthManager(cfg, db)
        revoked = auth.revoke_all_sessions()
    print(f'owner credentials updated (revoked_sessions={revoked})')
    return 0


def _cmd_init_db(args: argparse.Namespace) -> int:
    cfg = FavConfig(
        db_path=args.db_path,
        auth_path=args.auth_path,
        site_root=args.site_root,
        enforce_permissions=not args.no_enforce_permissions,
    )
    db = FavDatabase(cfg)
    db.init_db()
    if cfg.enforce_permissions and cfg.auth_path.parent.exists():
        verify_private_storage_permissions(cfg.db_path, cfg.auth_path)
    print(f'initialized favorites database at {cfg.db_path}')
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    allowed = tuple(args.allowed_origins) if args.allowed_origins else DEFAULT_ALLOWED_ORIGINS
    cfg = FavConfig(
        db_path=args.db_path,
        auth_path=args.auth_path,
        site_root=args.site_root,
        site_prev_root=args.site_prev_root,
        allowed_origins=allowed,
        cookie_name=args.cookie_name,
        cookie_secure=not args.insecure_cookie,
        static_reserve_bytes=args.static_reserve_bytes,
        db_cap_bytes=args.db_cap_bytes,
        max_media_total_bytes=args.max_media_total_bytes,
        enforce_permissions=not args.no_enforce_permissions,
        socket_mode=args.socket_mode,
    )
    app = FavApplication(cfg)
    app.startup_check()

    if args.tcp_host:
        server = make_tcp_server(app, host=args.tcp_host, port=args.tcp_port)
        bind_desc = f'http://{server.server_address[0]}:{server.server_address[1]}'
    else:
        server = make_unix_server(app, args.unix_socket)
        bind_desc = f'unix://{args.unix_socket}'

    def _shutdown_handler(_signum, _frame) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _shutdown_handler)
    print(f'shiguang-fav listening on {bind_desc}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.cmd == 'passwd':
        return _cmd_passwd(args)
    if args.cmd == 'init-db':
        return _cmd_init_db(args)
    if args.cmd == 'serve':
        return _cmd_serve(args)
    return 2
