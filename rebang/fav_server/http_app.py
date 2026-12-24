"""Lightweight Python 3.10 stdlib HTTP server supporting Unix Domain Socket and loopback TCP.

Security invariants:
- Unix Domain Socket production default (/run/shiguang-fav/api.sock, 0660); 127.0.0.1:0 for tests
- Every /api/fav/* response includes Cache-Control: private, no-store, Pragma: no-cache,
  Vary: Cookie, Referrer-Policy: no-referrer, X-Content-Type-Options: nosniff
- Every POST enforces exact Origin whitelist + Content-Type: application/json
- Client IP taken ONLY from controlled X-Real-IP (never X-Forwarded-For)
- Bounded concurrency semaphore for 957 MiB RAM DO host
- Sanitized access logs (never prints passwords, cookies, titles, bodies, URLs, or tickets)
"""
from __future__ import annotations

import ipaddress
import json
import os
import socketserver
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import parse_qs, urlsplit

from .auth import AuthManager, SessionInfo
from .config import (
    API_PREFIX,
    MAX_IMPORT_BODY_BYTES,
    MAX_JSON_BODY_BYTES,
    MAX_SAVE_BODY_BYTES,
    FavConfig,
)
from .db import FavDatabase, verify_private_storage_permissions
from .export_zip import stream_export_zip
from .service import FavService
from .site_reader import SiteReader

SECURITY_HEADERS = (
    ('Cache-Control', 'private, no-store'),
    ('Pragma', 'no-cache'),
    ('Vary', 'Cookie'),
    ('Referrer-Policy', 'no-referrer'),
    ('X-Content-Type-Options', 'nosniff'),
)


class FavApplication:
    """Container wiring FavConfig, FavDatabase, AuthManager, SiteReader, and FavService."""

    def __init__(self, config: FavConfig, *, log_stream: TextIO | None = None) -> None:
        self.config = config
        self.db = FavDatabase(config)
        self.auth = AuthManager(config, self.db)
        self.site_reader = SiteReader(config)
        self.service = FavService(config, self.db, self.auth, self.site_reader)
        self.log_stream = log_stream if log_stream is not None else sys.stderr
        self._concurrency = threading.BoundedSemaphore(config.max_concurrent_requests)
        self._export_lock = threading.Lock()

    def startup_check(self) -> None:
        self.db.init_db()
        if self.config.enforce_permissions:
            verify_private_storage_permissions(self.config.db_path, self.config.auth_path)


_KNOWN_EXACT_ROUTES = frozenset((
    '/auth/status',
    '/auth/login',
    '/auth/logout',
    '/auth/revoke-all',
    '/state',
    '/ops/save',
    '/ops/refill',
    '/ops/trash',
    '/ops/restore',
    '/items',
    '/import/commit',
    '/export/ticket',
))


def _sanitize_route_for_log(path: str) -> str:
    if not path.startswith(API_PREFIX):
        return '/<other>'
    sub = path[len(API_PREFIX):]
    if sub in _KNOWN_EXACT_ROUTES:
        return API_PREFIX + sub
    if sub.startswith('/items/') and len(sub) > len('/items/'):
        return API_PREFIX + '/items/<id>'
    if sub.startswith('/media/') and len(sub) > len('/media/'):
        return API_PREFIX + '/media/<sha256>'
    if sub.startswith('/export/download/') and len(sub) > len('/export/download/'):
        return API_PREFIX + '/export/download/<ticket>'
    return API_PREFIX + '/<unknown>'


def _parse_cookie(cookie_header: str | None, name: str) -> str | None:
    if not cookie_header:
        return None
    for part in cookie_header.split(';'):
        k, sep, v = part.strip().partition('=')
        if sep and k.strip() == name:
            val = v.strip()
            return val if val else None
    return None


def _is_json_content_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    media_type = content_type.split(';', 1)[0].strip().lower()
    return media_type == 'application/json'


class FavRequestHandler(BaseHTTPRequestHandler):
    server_version = 'shiguang-fav'
    sys_version = ''
    protocol_version = 'HTTP/1.0'
    app: FavApplication  # bound by server factory

    def setup(self) -> None:
        super().setup()
        self._headers_sent = False
        try:
            self.connection.settimeout(self.app.config.socket_timeout_seconds)
        except OSError:
            pass

    def end_headers(self) -> None:
        self._headers_sent = True
        super().end_headers()

    def address_string(self) -> str:
        # On Unix Domain Sockets client_address is '' instead of (host, port).
        if isinstance(self.client_address, tuple) and self.client_address:
            return str(self.client_address[0])
        return 'unix'

    def log_message(self, fmt: str, *args: object) -> None:
        # Suppress default BaseHTTPRequestHandler logging (it logs raw query strings/paths).
        del fmt, args

    def _log_access(self, method: str, path: str, status: int, start_mono: float) -> None:
        elapsed_ms = int((time.monotonic() - start_mono) * 1000)
        route = _sanitize_route_for_log(path)
        try:
            self.app.log_stream.write(f'{method} {route} {status} {elapsed_ms}ms\n')
            self.app.log_stream.flush()
        except OSError:
            pass

    def _client_ip(self) -> str:
        peer = self.address_string()
        trusted_peer = peer in ('unix', '127.0.0.1', '::1')
        if self.app.config.trust_real_ip_header and trusted_peer:
            raw_real_ip = (self.headers.get('X-Real-IP') or '').strip()
            if raw_real_ip:
                try:
                    return str(ipaddress.ip_address(raw_real_ip))
                except ValueError:
                    pass
        return peer

    def _cookie_token(self) -> str | None:
        return _parse_cookie(self.headers.get('Cookie'), self.app.config.cookie_name)

    def _authenticate(self, *, touch: bool = True) -> SessionInfo | None:
        return self.app.auth.authenticate_token(self._cookie_token(), touch=touch)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Override stdlib HTML error response so ALL error codes (400/414/501/etc.) carry security headers + JSON (B9)."""
        del explain
        short_msg = message or self.responses.get(code, ('Error',))[0]
        payload = {'error': f'HTTP_{code}', 'message': str(short_msg)}
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        try:
            # Ensure malformed requests (where stdlib left request_version='HTTP/0.9') still emit full HTTP headers
            if getattr(self, 'request_version', 'HTTP/0.9') == 'HTTP/0.9':
                self.request_version = self.protocol_version
            self.send_response(code, short_msg)
            self._send_security_headers()
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Connection', 'close')
            self.end_headers()
            if getattr(self, 'command', '') != 'HEAD' and code >= 200 and code not in (204, 205, 304):
                self.wfile.write(raw)
        except OSError:
            pass
        self.close_connection = True

    def _send_security_headers(self) -> None:
        for k, v in SECURITY_HEADERS:
            self.send_header(k, v)

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> int:
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self._send_security_headers()
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Connection', 'close')
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)
        return status

    def _send_bytes(self, status: int, content_type: str, data: bytes) -> int:
        self.send_response(status)
        self._send_security_headers()
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)
        return status

    def _check_post_guards(self) -> tuple[int, dict[str, Any]] | None:
        origin = (self.headers.get('Origin') or '').strip()
        if origin not in self.app.config.allowed_origins:
            return (403, {'error': 'ORIGIN_FORBIDDEN', 'message': 'invalid or missing Origin'})
        if not _is_json_content_type(self.headers.get('Content-Type')):
            return (415, {'error': 'UNSUPPORTED_MEDIA_TYPE', 'message': 'Content-Type must be application/json'})
        return None

    def _read_json_body(self, *, max_bytes: int, allow_list: bool = False) -> tuple[object | None, tuple[int, dict[str, Any]] | None]:
        raw_len = self.headers.get('Content-Length')
        if raw_len is None:
            return (None, (411, {'error': 'LENGTH_REQUIRED', 'message': 'Content-Length header required'}))
        try:
            length = int(raw_len.strip())
        except ValueError:
            return (None, (400, {'error': 'INVALID_CONTENT_LENGTH', 'message': 'invalid Content-Length'}))
        if length < 0:
            return (None, (400, {'error': 'INVALID_CONTENT_LENGTH', 'message': 'invalid Content-Length'}))
        if length > max_bytes:
            return (None, (413, {'error': 'PAYLOAD_TOO_LARGE', 'message': 'request body too large'}))
        raw = self.rfile.read(length) if length > 0 else b'{}'
        if len(raw) > max_bytes:
            return (None, (413, {'error': 'PAYLOAD_TOO_LARGE', 'message': 'request body too large'}))
        try:
            parsed = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return (None, (400, {'error': 'INVALID_JSON', 'message': 'malformed JSON body'}))
        if allow_list:
            if not isinstance(parsed, (dict, list)):
                return (None, (400, {'error': 'INVALID_PAYLOAD', 'message': 'JSON object or array required'}))
            return (parsed, None)
        if not isinstance(parsed, dict):
            return (None, (400, {'error': 'INVALID_PAYLOAD', 'message': 'JSON object required'}))
        return (parsed, None)

    def _dispatch_with_limit(self, method: str) -> None:
        start_mono = time.monotonic()
        parsed_url = urlsplit(self.path)
        path = parsed_url.path
        acquired = self.app._concurrency.acquire(blocking=False)
        if not acquired:
            status = self._send_json(503, {'error': 'SERVER_BUSY', 'message': 'too many concurrent requests'})
            self._log_access(method, path, status, start_mono)
            return
        status = 500
        try:
            if method == 'GET':
                status = self._handle_get(path, parsed_url.query)
            elif method == 'POST':
                status = self._handle_post(path)
            else:
                status = self._send_json(405, {'error': 'METHOD_NOT_ALLOWED', 'message': 'method not allowed'})
        except Exception as exc:
            # Log only exception class name (never payload, cookies, or content)
            try:
                self.app.log_stream.write(f'ERROR {method} {_sanitize_route_for_log(path)} {type(exc).__name__}\n')
                self.app.log_stream.flush()
            except OSError:
                pass
            if not self._headers_sent:
                status = self._send_json(500, {'error': 'INTERNAL_ERROR', 'message': 'internal server error'})
            else:
                # B7: mid-stream failure (e.g. ZIP export) — abort connection immediately
                self.close_connection = True
                try:
                    self.connection.close()
                except OSError:
                    pass
                status = 500
        finally:
            self.app._concurrency.release()
            self._log_access(method, path, status, start_mono)

    def do_GET(self) -> None:
        self._dispatch_with_limit('GET')

    def do_POST(self) -> None:
        self._dispatch_with_limit('POST')

    def do_HEAD(self) -> None:
        self._dispatch_with_limit('HEAD')

    def do_OPTIONS(self) -> None:
        self._dispatch_with_limit('OPTIONS')

    def do_TRACE(self) -> None:
        self._dispatch_with_limit('TRACE')

    def do_PUT(self) -> None:
        self._dispatch_with_limit('PUT')

    def do_DELETE(self) -> None:
        self._dispatch_with_limit('DELETE')

    def do_PATCH(self) -> None:
        self._dispatch_with_limit('PATCH')

    def _handle_get(self, path: str, query_str: str) -> int:
        if not path.startswith(API_PREFIX + '/'):
            return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'not found'})
        sub = path[len(API_PREFIX):]

        if sub == '/auth/status':
            session = self._authenticate(touch=True)
            code, body = self.app.service.auth_status(session)
            return self._send_json(code, body)

        # Explicitly reject GET on POST-only auth/ops/import/export-ticket endpoints
        if sub in (
            '/auth/login', '/auth/logout', '/auth/revoke-all',
            '/ops/save', '/ops/refill', '/ops/trash', '/ops/restore',
            '/import/commit', '/export/ticket',
        ):
            return self._send_json(405, {'error': 'METHOD_NOT_ALLOWED', 'message': 'use POST'})

        # Every remaining GET endpoint requires valid authentication
        session = self._authenticate(touch=True)
        if session is None:
            return self._send_json(401, {'error': 'UNAUTHORIZED', 'message': 'login required'})

        if sub == '/state':
            code, body = self.app.service.get_state()
            return self._send_json(code, body)

        if sub == '/items':
            qs = parse_qs(query_str, keep_blank_values=True)
            state = (qs.get('state') or ['active'])[0] or 'active'
            source = (qs.get('source') or [''])[0]
            cursor = (qs.get('cursor') or [''])[0]
            limit_raw = (qs.get('limit') or ['30'])[0]
            try:
                limit = int(limit_raw)
            except ValueError:
                return self._send_json(400, {'error': 'INVALID_LIMIT', 'message': 'limit must be integer'})
            code, body = self.app.service.list_items(state=state, source=source, cursor=cursor, limit=limit)
            return self._send_json(code, body)

        if sub.startswith('/items/'):
            fav_id = sub[len('/items/'):]
            if '/' in fav_id or not fav_id:
                return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'not found'})
            code, body = self.app.service.get_item(fav_id)
            return self._send_json(code, body)

        if sub.startswith('/media/'):
            sha256 = sub[len('/media/'):]
            if '/' in sha256 or not sha256:
                return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'not found'})
            blob = self.app.service.get_media_blob(sha256)
            if blob is None:
                return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'media not found'})
            mime, raw = blob
            return self._send_bytes(200, mime, raw)

        if sub.startswith('/export/download/'):
            ticket = sub[len('/export/download/'):]
            if '/' in ticket or not ticket:
                return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'not found'})
            # B7: limit to 1 concurrent streaming ZIP export so DO 957 MiB RAM stays bounded
            if not self.app._export_lock.acquire(blocking=False):
                return self._send_json(429, {'error': 'EXPORT_IN_PROGRESS', 'message': 'another export is already running'})
            try:
                if not self.app.auth.consume_export_ticket(ticket, session):
                    return self._send_json(403, {'error': 'INVALID_EXPORT_TICKET', 'message': 'ticket invalid or expired'})
                self.send_response(200)
                self._send_security_headers()
                self.send_header('Content-Type', 'application/zip')
                self.send_header('Content-Disposition', 'attachment; filename="shiguang-favorites-export.zip"')
                self.send_header('X-Accel-Buffering', 'no')
                self.send_header('Connection', 'close')
                self.end_headers()
                stream_export_zip(self.app.db, self.wfile, now_ts=self.app.config.now_fn())
                return 200
            finally:
                self.app._export_lock.release()

        return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'not found'})

    def _handle_post(self, path: str) -> int:
        if not path.startswith(API_PREFIX + '/'):
            return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'not found'})
        sub = path[len(API_PREFIX):]

        guard_err = self._check_post_guards()
        if guard_err is not None:
            return self._send_json(guard_err[0], guard_err[1])

        if sub == '/auth/login':
            body, err = self._read_json_body(max_bytes=MAX_JSON_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            assert isinstance(body, dict)
            code, payload, cookie_hdr = self.app.service.auth_login(
                body, client_ip=self._client_ip(), existing_token=self._cookie_token()
            )
            extra = [('Set-Cookie', cookie_hdr)] if cookie_hdr else None
            return self._send_json(code, payload, extra_headers=extra)

        # All other POST endpoints require an active authenticated session
        session = self._authenticate(touch=True)
        if session is None:
            return self._send_json(401, {'error': 'UNAUTHORIZED', 'message': 'login required'})

        if sub == '/auth/logout':
            _, err = self._read_json_body(max_bytes=MAX_JSON_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            code, payload, cookie_hdr = self.app.service.auth_logout(session)
            return self._send_json(code, payload, extra_headers=[('Set-Cookie', cookie_hdr)])

        if sub == '/auth/revoke-all':
            body, err = self._read_json_body(max_bytes=MAX_JSON_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            assert isinstance(body, dict)
            code, payload, cookie_hdr = self.app.service.auth_revoke_all(
                session, body, client_ip=self._client_ip()
            )
            extra = [('Set-Cookie', cookie_hdr)] if cookie_hdr else None
            return self._send_json(code, payload, extra_headers=extra)

        if sub == '/ops/save':
            body, err = self._read_json_body(max_bytes=MAX_SAVE_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            assert isinstance(body, dict)
            code, payload = self.app.service.op_save(body)
            return self._send_json(code, payload)

        if sub == '/ops/refill':
            body, err = self._read_json_body(max_bytes=MAX_JSON_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            assert isinstance(body, dict)
            code, payload = self.app.service.op_refill(body)
            return self._send_json(code, payload)

        if sub == '/ops/trash':
            body, err = self._read_json_body(max_bytes=MAX_JSON_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            assert isinstance(body, dict)
            code, payload = self.app.service.op_trash(body)
            return self._send_json(code, payload)

        if sub == '/ops/restore':
            body, err = self._read_json_body(max_bytes=MAX_JSON_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            assert isinstance(body, dict)
            code, payload = self.app.service.op_restore(body)
            return self._send_json(code, payload)

        if sub == '/import/commit':
            body, err = self._read_json_body(max_bytes=MAX_IMPORT_BODY_BYTES, allow_list=True)
            if err is not None:
                return self._send_json(err[0], err[1])
            code, payload = self.app.service.import_commit(body)
            return self._send_json(code, payload)

        if sub == '/export/ticket':
            body, err = self._read_json_body(max_bytes=MAX_JSON_BODY_BYTES)
            if err is not None:
                return self._send_json(err[0], err[1])
            assert isinstance(body, dict)
            code, payload = self.app.service.export_issue_ticket(session, body, client_ip=self._client_ip())
            return self._send_json(code, payload)

        return self._send_json(404, {'error': 'NOT_FOUND', 'message': 'not found'})


class ThreadingFavTCPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32


class ThreadingFavUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, socket_path: str, handler_cls: type[FavRequestHandler], *, socket_mode: int = 0o660) -> None:
        self.socket_path = Path(socket_path)
        self.socket_mode = socket_mode
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            st = os.lstat(self.socket_path)
            if not stat.S_ISSOCK(st.st_mode):
                raise RuntimeError(f'refusing to overwrite non-socket file: {self.socket_path}')
            self.socket_path.unlink()
        super().__init__(str(self.socket_path), handler_cls)
        os.chmod(self.socket_path, self.socket_mode)

    def server_close(self) -> None:
        super().server_close()
        try:
            if self.socket_path.exists() and stat.S_ISSOCK(os.lstat(self.socket_path).st_mode):
                self.socket_path.unlink()
        except OSError:
            pass


def make_tcp_server(
    app: FavApplication, *, host: str = '127.0.0.1', port: int = 0
) -> ThreadingFavTCPServer:
    handler_cls = type('BoundFavHandler', (FavRequestHandler,), {'app': app})
    return ThreadingFavTCPServer((host, port), handler_cls)


def make_unix_server(app: FavApplication, socket_path: str | Path) -> ThreadingFavUnixServer:
    handler_cls = type('BoundFavHandler', (FavRequestHandler,), {'app': app})
    return ThreadingFavUnixServer(str(socket_path), handler_cls, socket_mode=app.config.socket_mode)
