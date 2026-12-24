"""Comprehensive unit, integration, and red-team tests for L1 favorites vault backend (item:925).

Covers:
- S1: Bilingual long article + 5 local images (K2 no-4-image-cap) + byte-cap clipping + merged.json + X 0 local media
- S2: preview_only / YouTube / current & past-day hotsearch / media_only_missing / body_pending + refill snapshot history
- S3: .news-sync-previous fallback, transient ENOENT retry, 410 NOT_IN_SITE, fallback_card degradation
- S4: Concurrency/idempotency (op_id replay, 409 IN_TRASH, 409 REV_CONFLICT, multi-device login, session rotation/expiry/revoke-all)
- S5: Legacy import/commit accounting identity, non-hot item_id uniqueness, trash preservation, malformed/limit/size rejections
- S6: Security red team (traversal, symlink escape, HTML/SVG/pixel-bomb images, Origin/Content-Type, XFF spoof vs X-Real-IP,
      auth isolation, orphaned media blob, export ticket expiry/reuse/theft, disk guard 507, log redaction, 0700/0600 permissions)
- S7: DELETE mode online Connection.backup(), streaming ZIP export structure & sanitization, Unix Domain Socket e2e,
      CLI passwd/init-db, and Python 3.10 stdlib / zero-network AST audit.
"""
from __future__ import annotations

import ast
import hashlib
import http.client
import io
import json
import os
import shutil
import socket
import sqlite3
import stat
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from rebang.fav_server import (
    API_PREFIX,
    FavApplication,
    FavConfig,
    PermissionCheckError,
    cli,
    make_tcp_server,
    make_unix_server,
    parse_image_header,
    sanitize_http_url,
    write_owner_file,
)
from rebang.fav_server.db import verify_private_storage_permissions
from rebang.fav_server.http_app import ThreadingFavTCPServer, ThreadingFavUnixServer
from rebang.fav_server.site_reader import SiteReader, _RebangTreeHandle

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'fav_synthetic'
FAV_SERVER_DIR = ROOT / 'rebang' / 'fav_server'

TEST_ORIGIN = 'https://news.kwinweng.com'
TEST_PASSWORD = 'correct-horse-battery-925'
TEST_COOKIE_NAME = 'sg_fav_test'


class _FakeClock:
    def __init__(self, start: float = 1_798_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Test-only HTTPConnection over AF_UNIX to verify Unix Domain Socket serving."""

    def __init__(self, socket_path: str, timeout: float = 10.0) -> None:
        super().__init__('localhost', timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class _FavTestHarness:
    """Starts a real loopback TCP (or Unix socket) FavApplication backed by temporary storage."""

    def __init__(
        self,
        tmp_dir: Path,
        *,
        site_root: Path | None = None,
        site_prev_root: Path | None = None,
        max_media_total_bytes: int = 2 * 1024 * 1024,
        static_reserve_bytes: int = 0,
        db_cap_bytes: int = 512 * 1024 * 1024,
        free_bytes_fn=None,
        cookie_name: str = TEST_COOKIE_NAME,
        cookie_secure: bool = False,
        rate_limit_per_ip: int = 10,
        rate_limit_global: int = 60,
        global_backoff_seconds: float = 0.0,
        import_batch_size: int = 10,
        import_batch_max_bytes: int = 4 * 1024 * 1024,
        enforce_permissions: bool = True,
        use_unix_socket: bool = False,
    ) -> None:
        self.tmp_dir = tmp_dir
        self.clock = _FakeClock()
        self.log_buf = io.StringIO()
        self.db_path = tmp_dir / 'db' / 'favorites.sqlite3'
        self.auth_path = tmp_dir / 'auth' / 'owner.json'
        write_owner_file(self.auth_path, TEST_PASSWORD, iterations=10_000, now_ts=self.clock())

        self.config = FavConfig(
            db_path=self.db_path,
            auth_path=self.auth_path,
            site_root=site_root if site_root is not None else (FIXTURE_DIR / 'site_live'),
            site_prev_root=site_prev_root if site_prev_root is not None else (FIXTURE_DIR / 'site_prev'),
            allowed_origins=(TEST_ORIGIN,),
            cookie_name=cookie_name,
            cookie_secure=cookie_secure,
            static_reserve_bytes=static_reserve_bytes,
            db_cap_bytes=db_cap_bytes,
            max_media_total_bytes=max_media_total_bytes,
            pbkdf2_iterations=10_000,
            rate_limit_per_ip=rate_limit_per_ip,
            rate_limit_global=rate_limit_global,
            global_backoff_seconds=global_backoff_seconds,
            import_batch_size=import_batch_size,
            import_batch_max_bytes=import_batch_max_bytes,
            enforce_permissions=enforce_permissions,
            now_fn=self.clock,
            free_bytes_fn=free_bytes_fn,
        )
        self.app = FavApplication(self.config, log_stream=self.log_buf)
        self.app.startup_check()
        self.use_unix_socket = use_unix_socket
        self.socket_path = tmp_dir / 'api.sock'
        if use_unix_socket:
            self.server = make_unix_server(self.app, self.socket_path)
            self.port = 0
        else:
            self.server = make_tcp_server(self.app, host='127.0.0.1', port=0)
            self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5.0)

    def request(
        self,
        method: str,
        path: str,
        *,
        body: object = None,
        raw_body: bytes | None = None,
        cookie: str | None = None,
        origin: str | None = TEST_ORIGIN,
        content_type: str | None = 'application/json',
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        headers: dict[str, str] = {}
        if cookie is not None:
            headers['Cookie'] = cookie
        if method == 'POST':
            if origin is not None:
                headers['Origin'] = origin
            if content_type is not None:
                headers['Content-Type'] = content_type
        if extra_headers:
            headers.update(extra_headers)

        payload_bytes: bytes | None = None
        if raw_body is not None:
            payload_bytes = raw_body
        elif body is not None:
            payload_bytes = json.dumps(body, ensure_ascii=False).encode('utf-8')
        elif method == 'POST':
            payload_bytes = b'{}'

        if payload_bytes is not None:
            headers['Content-Length'] = str(len(payload_bytes))

        conn: http.client.HTTPConnection
        if self.use_unix_socket:
            conn = _UnixHTTPConnection(str(self.socket_path), timeout=10.0)
        else:
            conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10.0)
        try:
            try:
                conn.request(method, path, body=payload_bytes, headers=headers)
            except (BrokenPipeError, ConnectionResetError):
                # Server may reject oversized Content-Length with 413 immediately before draining body
                pass
            resp = conn.getresponse()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            data = resp.read()
            return (resp.status, resp_headers, data)
        finally:
            conn.close()

    def json_request(self, method: str, path: str, **kwargs) -> tuple[int, dict[str, str], dict]:
        status, headers, raw = self.request(method, path, **kwargs)
        return status, headers, json.loads(raw.decode('utf-8'))

    def login(self, password: str = TEST_PASSWORD, device_label: str = 'mac-test', **kwargs) -> tuple[int, str, dict]:
        status, headers, doc = self.json_request(
            'POST',
            f'{API_PREFIX}/auth/login',
            body={'password': password, 'device_label': device_label},
            **kwargs,
        )
        set_cookie = headers.get('set-cookie', '')
        cookie_pair = set_cookie.split(';', 1)[0] if set_cookie else ''
        return status, cookie_pair, doc


def _assert_security_headers(tc: unittest.TestCase, headers: dict[str, str]) -> None:
    tc.assertEqual(headers.get('cache-control'), 'private, no-store')
    tc.assertEqual(headers.get('pragma'), 'no-cache')
    tc.assertEqual(headers.get('vary'), 'Cookie')
    tc.assertEqual(headers.get('referrer-policy'), 'no-referrer')
    tc.assertEqual(headers.get('x-content-type-options'), 'nosniff')


class FavServerS1ToS5Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.harness = _FavTestHarness(self.tmp_dir)
        status, self.cookie, _ = self.harness.login()
        self.assertEqual(status, 200)

    def tearDown(self) -> None:
        self.harness.close()
        self._tmp.cleanup()

    def test_s1_translated_long_article_5_images_orig_merged_and_x_remote_media(self) -> None:
        # S1: translated long article with 5 local images (>4: K2 no-4-image-cap) + verified orig
        st, hdrs, saved = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-s1-main', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
        )
        self.assertEqual(st, 200)
        _assert_security_headers(self, hdrs)
        self.assertEqual(saved['completeness'], 'full_body')
        self.assertEqual(saved['orig_status'], 'saved')
        self.assertEqual(saved['capture_source'], 'site_live')
        self.assertEqual(saved['media_saved_count'], 5)
        self.assertEqual(saved['media_total_count'], 5)

        # Verify full item detail & media download order (4 body block images first, then cover)
        st, _, detail = self.harness.json_request('GET', f'{API_PREFIX}/items/{saved["favorite_id"]}', cookie=self.cookie)
        self.assertEqual(st, 200)
        self.assertEqual([m['role'] for m in detail['media']], ['block', 'block', 'block', 'block', 'cover'])
        self.assertEqual(detail['payload']['orig']['v'], 1)
        self.assertEqual(len(detail['payload']['orig']['texts']), 6)

        for entry in detail['media']:
            m_st, m_hdrs, m_bytes = self.harness.request('GET', entry['media_url'], cookie=self.cookie)
            self.assertEqual(m_st, 200)
            _assert_security_headers(self, m_hdrs)
            self.assertEqual(m_hdrs['content-type'], entry['mime'])
            self.assertEqual(hashlib.sha256(m_bytes).hexdigest(), entry['blob_sha256'])

        # S1 folded item inside merged.json
        st, _, merged_saved = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-s1-merged', 'item_type': 'news', 'item_id': 'github-blog:s1-merged-folded'},
        )
        self.assertEqual(st, 200)
        self.assertEqual(merged_saved['completeness'], 'full_body')
        self.assertEqual(merged_saved['orig_status'], 'not_applicable')

        # S1/S2: X post with 2 external remote images -> 0 local saved, honest 0/2 count + orig saved
        st, _, x_saved = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-s2-x', 'item_type': 'post', 'item_id': 'x-karpathy:s2-x-remote-images'},
        )
        self.assertEqual(st, 200)
        self.assertEqual(x_saved['completeness'], 'full_body')
        self.assertEqual(x_saved['orig_status'], 'saved')
        self.assertEqual(x_saved['media_saved_count'], 0)
        self.assertEqual(x_saved['media_total_count'], 2)
        _, _, x_detail = self.harness.json_request('GET', f'{API_PREFIX}/items/{x_saved["favorite_id"]}', cookie=self.cookie)
        self.assertEqual([m['status'] for m in x_detail['media']], ['remote_not_fetched', 'remote_not_fetched'])

    def test_s1_media_total_byte_budget_clips_in_body_then_cover_order(self) -> None:
        # Compute exact sizes of S1's 4 body images + cover to choose a tight cap that keeps first 2 block images only
        s1_dir = FIXTURE_DIR / 'site_live' / 'rebang' / 'media' / 's1'
        fig1_sz = (s1_dir / 'fig-1.jpg').stat().st_size
        fig2_sz = (s1_dir / 'fig-2.webp').stat().st_size
        budget = fig1_sz + fig2_sz

        with tempfile.TemporaryDirectory() as sub_tmp:
            h = _FavTestHarness(Path(sub_tmp), max_media_total_bytes=budget)
            try:
                _, cookie, _ = h.login()
                st, _, res = h.json_request(
                    'POST',
                    f'{API_PREFIX}/ops/save',
                    cookie=cookie,
                    body={'op_id': 'op-cap', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
                )
                self.assertEqual(st, 200)
                self.assertEqual(res['media_saved_count'], 2)
                self.assertEqual(res['media_total_count'], 5)
                _, _, detail = h.json_request('GET', f'{API_PREFIX}/items/{res["favorite_id"]}', cookie=cookie)
                self.assertEqual(
                    [m['status'] for m in detail['media']],
                    ['saved', 'saved', 'over_limit', 'over_limit', 'over_limit'],
                )
            finally:
                h.close()

    def test_s2_preview_youtube_hotsearch_media_only_and_body_pending_refill(self) -> None:
        # S4 preview_policy blog
        st, _, blog = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-blog', 'item_type': 'post', 'item_id': 'blog-codingnow:s4-preview-policy'},
        )
        self.assertEqual(st, 200)
        self.assertEqual(blog['completeness'], 'preview_only')
        self.assertEqual(blog['orig_status'], 'not_applicable')
        self.assertEqual(blog['media_saved_count'], 0)

        # S6 YouTube video
        st, _, yt = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-yt', 'item_type': 'post', 'item_id': 'youtube-UCXUPKJO5MZQN11PqgIvyuvQ:s6-youtube-video'},
        )
        self.assertEqual(st, 200)
        self.assertEqual(yt['completeness'], 'preview_only')
        self.assertEqual(yt['media_saved_count'], 0)
        _, _, yt_detail = self.harness.json_request('GET', f'{API_PREFIX}/items/{yt["favorite_id"]}', cookie=self.cookie)
        self.assertEqual(
            yt_detail['payload']['blogger']['embeds'][0]['url'],
            'https://www.youtube-nocookie.com/embed/synthetic01',
        )

        # S5 current hotsearch & past-day hotsearch (same item_id hot:baidu:1, different canonical_url!)
        st, _, hot_cur = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={
                'op_id': 'op-hot-cur',
                'item_type': 'hot',
                'item_id': 'hot:baidu:1',
                'canonical_url': 'https://example.test/hot/2026-12-23/baidu-1',
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(hot_cur['completeness'], 'link_only')

        st, _, hot_past = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={
                'op_id': 'op-hot-past',
                'item_type': 'hot',
                'item_id': 'hot:baidu:1',
                'canonical_url': 'https://example.test/hot/2026-12-21/baidu-1',
                'hot_date': '2026-12-21',
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(hot_past['completeness'], 'link_only')
        self.assertNotEqual(hot_cur['favorite_id'], hot_past['favorite_id'])

        # S7 media-only missing (intact parent media/s7/ dir, single missing file)
        with tempfile.TemporaryDirectory() as s7_tmp:
            s7_live = Path(s7_tmp) / 'live'
            shutil.copytree(FIXTURE_DIR / 'site_live', s7_live)
            (s7_live / 'rebang' / 'media' / 's7').mkdir(parents=True, exist_ok=True)
            h_s7 = _FavTestHarness(Path(s7_tmp) / 'state', site_root=s7_live, site_prev_root=None)
            try:
                _, ck_s7, _ = h_s7.login()
                st, _, mom = h_s7.json_request(
                    'POST',
                    f'{API_PREFIX}/ops/save',
                    cookie=ck_s7,
                    body={'op_id': 'op-s7-mom', 'item_type': 'post', 'item_id': 'weibo-1560906700:s7-media-only-missing'},
                )
                self.assertEqual(st, 200)
                self.assertEqual(mom['completeness'], 'media_only_missing')
                self.assertEqual(mom['media_saved_count'], 0)
                self.assertEqual(mom['media_total_count'], 1)
            finally:
                h_s7.close()

        # S3 body_pending stays pending on refill when still pending
        st, _, pend = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-s3-pend', 'item_type': 'news', 'item_id': 'ieee-spectrum:s3-body-pending'},
        )
        self.assertEqual(st, 200)
        self.assertEqual(pend['completeness'], 'body_pending')
        st, _, still = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/refill',
            cookie=self.cookie,
            body={'op_id': 'op-s3-refill-still', 'favorite_id': pend['favorite_id'], 'expected_rev': pend['rev']},
        )
        self.assertEqual(st, 409)
        self.assertEqual(still['error'], 'STILL_BODY_PENDING')

        # S3 body_pending -> translated full_body refill across tree update (prev -> live)
        with tempfile.TemporaryDirectory() as refill_tmp:
            live_dir = Path(refill_tmp) / 'live'
            shutil.copytree(FIXTURE_DIR / 'site_prev', live_dir)
            h = _FavTestHarness(Path(refill_tmp) / 'state', site_root=live_dir, site_prev_root=None)
            try:
                _, ck, _ = h.login()
                st, _, first = h.json_request(
                    'POST',
                    f'{API_PREFIX}/ops/save',
                    cookie=ck,
                    body={'op_id': 'op-ref-1', 'item_type': 'news', 'item_id': 'ieee-spectrum:s3-body-refilled'},
                )
                self.assertEqual(st, 200)
                self.assertEqual(first['completeness'], 'body_pending')
                self.assertEqual(first['snapshot_seq'], 1)

                # Simulate site_live receiving the completed translation
                shutil.rmtree(live_dir)
                shutil.copytree(FIXTURE_DIR / 'site_live', live_dir)

                st, _, refilled = h.json_request(
                    'POST',
                    f'{API_PREFIX}/ops/refill',
                    cookie=ck,
                    body={'op_id': 'op-ref-2', 'favorite_id': first['favorite_id'], 'expected_rev': first['rev']},
                )
                self.assertEqual(st, 200)
                self.assertEqual(refilled['completeness'], 'full_body')
                self.assertEqual(refilled['orig_status'], 'saved')
                self.assertEqual(refilled['snapshot_seq'], 2)
                self.assertEqual(refilled['rev'], 2)

                # Old snapshot_seq=1 must remain preserved with is_current=0
                with h.app.db.read_connection() as conn:
                    snaps = conn.execute(
                        'SELECT snapshot_seq, is_current, completeness FROM snapshots WHERE favorite_id = ? ORDER BY snapshot_seq',
                        (first['favorite_id'],),
                    ).fetchall()
                self.assertEqual(
                    [(r['snapshot_seq'], r['is_current'], r['completeness']) for r in snaps],
                    [(1, 0, 'body_pending'), (2, 1, 'full_body')],
                )

                # Refilling again on a full_body item is rejected
                st, _, not_pend = h.json_request(
                    'POST',
                    f'{API_PREFIX}/ops/refill',
                    cookie=ck,
                    body={'op_id': 'op-ref-3', 'favorite_id': first['favorite_id'], 'expected_rev': refilled['rev']},
                )
                self.assertEqual(st, 409)
                self.assertEqual(not_pend['error'], 'NOT_BODY_PENDING')
            finally:
                h.close()

    def test_s3_prev_tree_fallback_not_in_site_410_and_fallback_card(self) -> None:
        # Item present only in site_prev (.news-sync-previous)
        st, _, prev_item = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-prev-tg', 'item_type': 'post', 'item_id': 'telegram-tnews365:prev-only-tg-local'},
        )
        self.assertEqual(st, 200)
        self.assertEqual(prev_item['capture_source'], 'site_prev')
        self.assertEqual(prev_item['completeness'], 'full_body')
        self.assertEqual(prev_item['media_saved_count'], 1)

        # Missing in both trees without fallback_card -> 410 NOT_IN_SITE
        st, _, gone = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-gone-1', 'item_type': 'news', 'item_id': 'bbc-world:completely-gone'},
        )
        self.assertEqual(st, 410)
        self.assertEqual(gone['error'], 'NOT_IN_SITE')

        # Missing in both trees WITH fallback_card -> saved as client_card_unverified & unsafe URL stripped
        st, _, fb = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={
                'op_id': 'op-gone-fb',
                'item_type': 'news',
                'item_id': 'bbc-world:completely-gone',
                'fallback_card': {
                    'title': '已下架报道标题',
                    'summary': '离线卡片摘要',
                    'url': 'javascript:alert(1)',
                    'source_id': 'bbc-world',
                    'source_name': 'BBC World',
                },
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(fb['capture_source'], 'client_card_unverified')
        self.assertEqual(fb['completeness'], 'legacy_card')
        self.assertEqual(fb['canonical_url'], '')

    def test_s4_idempotency_conflicts_multi_device_and_session_lifecycle(self) -> None:
        # Save once, replay exact same op_id -> idempotent, server_rev unchanged
        st1, _, s1 = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-idem-1', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
        )
        self.assertEqual(st1, 200)
        st2, _, s2 = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-idem-1', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
        )
        self.assertEqual(st2, 200)
        self.assertEqual(s1, s2)

        # Save already active item with a DIFFERENT op_id -> idempotent 200, already_saved=True
        st3, _, s3 = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-idem-2', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
        )
        self.assertEqual(st3, 200)
        self.assertTrue(s3['already_saved'])
        self.assertEqual(s3['favorite_id'], s1['favorite_id'])

        # Trash with wrong rev -> 409 REV_CONFLICT
        st, _, conflict = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/trash',
            cookie=self.cookie,
            body={'op_id': 'op-trash-badrev', 'favorite_id': s1['favorite_id'], 'expected_rev': 99},
        )
        self.assertEqual(st, 409)
        self.assertEqual(conflict['error'], 'REV_CONFLICT')
        self.assertEqual(conflict['rev'], 1)

        # Trash with right rev -> rev=2, duplicate op_id replays 200 instead of 409
        st, _, trashed = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/trash',
            cookie=self.cookie,
            body={'op_id': 'op-trash-ok', 'favorite_id': s1['favorite_id'], 'expected_rev': 1},
        )
        self.assertEqual(st, 200)
        self.assertEqual(trashed['state'], 'trashed')
        self.assertEqual(trashed['rev'], 2)

        st_rep, _, trashed_rep = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/trash',
            cookie=self.cookie,
            body={'op_id': 'op-trash-ok', 'favorite_id': s1['favorite_id'], 'expected_rev': 1},
        )
        self.assertEqual(st_rep, 200)
        self.assertEqual(trashed_rep, trashed)

        # Saving a trashed item -> 409 IN_TRASH with favorite_id and rev
        st, _, in_trash = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-save-trashed', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
        )
        self.assertEqual(st, 409)
        self.assertEqual(in_trash['error'], 'IN_TRASH')
        self.assertEqual(in_trash['favorite_id'], s1['favorite_id'])
        self.assertEqual(in_trash['rev'], 2)

        # Explicit restore -> active, rev=3
        st, _, restored = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/restore',
            cookie=self.cookie,
            body={'op_id': 'op-restore-ok', 'favorite_id': s1['favorite_id'], 'expected_rev': 2},
        )
        self.assertEqual(st, 200)
        self.assertEqual(restored['state'], 'active')
        self.assertEqual(restored['rev'], 3)

        # Second empty device logs in -> sees full /state & /items without overwriting anything
        st_dev2, cookie_dev2, _ = self.harness.login(device_label='iphone-empty')
        self.assertEqual(st_dev2, 200)
        st, _, state_doc = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=cookie_dev2)
        self.assertEqual(st, 200)
        self.assertEqual(len(state_doc['items']), 1)
        self.assertEqual(state_doc['items'][0]['favorite_id'], s1['favorite_id'])

        # Session rotation: logging in again with existing cookie revokes old cookie
        st_rot, cookie_rot, _ = self.harness.login(device_label='iphone-rotated', cookie=cookie_dev2)
        self.assertEqual(st_rot, 200)
        self.assertNotEqual(cookie_rot, cookie_dev2)
        st_old, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=cookie_dev2)
        self.assertEqual(st_old, 401)
        st_new, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=cookie_rot)
        self.assertEqual(st_new, 200)

        # Single logout revokes only cookie_rot, leaving self.cookie valid
        st_lo, _, _ = self.harness.json_request('POST', f'{API_PREFIX}/auth/logout', cookie=cookie_rot, body={})
        self.assertEqual(st_lo, 200)
        st_after_lo, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=cookie_rot)
        self.assertEqual(st_after_lo, 401)
        st_dev1, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=self.cookie)
        self.assertEqual(st_dev1, 200)

        # revoke-all requires correct password, then revokes ALL sessions
        st_bad, _, _ = self.harness.json_request(
            'POST', f'{API_PREFIX}/auth/revoke-all', cookie=self.cookie, body={'password': 'wrong-password'}
        )
        self.assertEqual(st_bad, 401)
        st_rev, _, rev_doc = self.harness.json_request(
            'POST', f'{API_PREFIX}/auth/revoke-all', cookie=self.cookie, body={'password': TEST_PASSWORD}
        )
        self.assertEqual(st_rev, 200)
        self.assertGreaterEqual(rev_doc['revoked_count'], 1)
        st_dead, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=self.cookie)
        self.assertEqual(st_dead, 401)

    def test_s4_session_idle_30d_and_abs_180d_expiry_and_pagination(self) -> None:
        # Advance 20 days -> touch refreshes idle expiry by another 30 days
        self.harness.clock.advance(20 * 86400)
        st, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=self.cookie)
        self.assertEqual(st, 200)

        # Advance 20 more days (40d total, 20d since last seen) -> still valid
        self.harness.clock.advance(20 * 86400)
        st, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=self.cookie)
        self.assertEqual(st, 200)

        # Advance 31 days with zero activity -> idle expired (401)
        self.harness.clock.advance(31 * 86400)
        st, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=self.cookie)
        self.assertEqual(st, 401)

        # Re-login and test absolute 180d ceiling even with periodic activity
        _, ck2, _ = self.harness.login()
        for _ in range(6):
            self.harness.clock.advance(25 * 86400)
            st, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=ck2)
            self.assertEqual(st, 200)
        # Total elapsed = 150d; advance 31d -> 181d > 180d abs_exp_at
        self.harness.clock.advance(31 * 86400)
        st, _, _ = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=ck2)
        self.assertEqual(st, 401)

        # Pagination test on GET /items
        _, ck3, _ = self.harness.login()
        for idx, item_id in enumerate((
            'mit-news-ai:s1-translated-long',
            'github-blog:s1-merged-folded',
            'x-karpathy:s2-x-remote-images',
        )):
            self.harness.clock.advance(10)
            st, _, _ = self.harness.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=ck3,
                body={'op_id': f'op-pg-{idx}', 'item_type': 'news', 'item_id': item_id},
            )
            self.assertEqual(st, 200)

        st, _, p1 = self.harness.json_request('GET', f'{API_PREFIX}/items?state=active&limit=2', cookie=ck3)
        self.assertEqual(st, 200)
        self.assertEqual(len(p1['items']), 2)
        self.assertIsNotNone(p1['next_cursor'])

        st, _, p2 = self.harness.json_request(
            'GET', f'{API_PREFIX}/items?state=active&limit=2&cursor={p1["next_cursor"]}', cookie=ck3
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(p2['items']), 1)
        self.assertIsNone(p2['next_cursor'])
        all_ids = [it['item_id'] for it in p1['items'] + p2['items']]
        self.assertEqual(len(set(all_ids)), 3)

    def test_s5_legacy_import_commit_identity_dedupe_trash_protection_and_limits(self) -> None:
        # Pre-save & trash x-karpathy so import must NOT resurrect it
        _, _, x_saved = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-pre-x', 'item_type': 'post', 'item_id': 'x-karpathy:s2-x-remote-images'},
        )
        self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/trash',
            cookie=self.cookie,
            body={'op_id': 'op-pre-x-trash', 'favorite_id': x_saved['favorite_id'], 'expected_rev': 1},
        )

        # Import mixed v1 fixture (7 entries: s1, prev-tg, x-karpathy[trashed], off-shelf-pure-id, off-shelf-card, dup s1, invalid)
        mixed = json.loads((FIXTURE_DIR / 'imports' / 'legacy_favorites_v1_mixed.json').read_text(encoding='utf-8'))
        st, _, rep1 = self.harness.json_request(
            'POST', f'{API_PREFIX}/import/commit', cookie=self.cookie, body=mixed
        )
        self.assertEqual(st, 200)
        self.assertTrue(rep1['identity_ok'])
        self.assertEqual(rep1['total_received'], 7)
        self.assertEqual(rep1['invalid_count'], 1)
        self.assertEqual(rep1['duplicate_in_batch'], 1)
        self.assertEqual(rep1['skipped_existing_trashed'], 1)
        self.assertEqual(rep1['skipped_existing_active'], 0)
        self.assertEqual(rep1['imported_backfilled'], 2)         # s1 + prev-only tg
        self.assertEqual(rep1['imported_legacy_card'], 1)        # bbc-world:off-shelf-card
        self.assertEqual(rep1['imported_pending_reconcile'], 1)  # bbc-world:off-shelf-pure-id
        self.assertEqual(rep1['imported_total'], 4)

        # Verify trashed x-karpathy remained trashed and was NOT resurrected
        _, _, state_doc = self.harness.json_request('GET', f'{API_PREFIX}/state', cookie=self.cookie)
        by_item_id = {row['item_id']: row for row in state_doc['items']}
        self.assertEqual(by_item_id['x-karpathy:s2-x-remote-images']['state'], 'trashed')
        self.assertEqual(by_item_id['bbc-world:off-shelf-card']['completeness'], 'legacy_card')
        self.assertEqual(by_item_id['bbc-world:off-shelf-pure-id']['completeness'], 'pending_reconcile')

        # Re-importing legacy array v1 fixture: s1 & off-shelf-pure-id already active -> skipped; blog backfilled!
        arr = json.loads((FIXTURE_DIR / 'imports' / 'legacy_favorites_v1_array.json').read_text(encoding='utf-8'))
        st, _, rep2 = self.harness.json_request(
            'POST', f'{API_PREFIX}/import/commit', cookie=self.cookie, body=arr
        )
        self.assertEqual(st, 200)
        self.assertTrue(rep2['identity_ok'])
        self.assertEqual(rep2['skipped_existing_active'], 2)
        self.assertEqual(rep2['imported_backfilled'], 1)

        # Verify saved_at is NULL with saved_at_kind='imported' for legacy entries without timestamp (M12)
        with self.harness.app.db.read_connection() as conn:
            row = conn.execute(
                "SELECT saved_at, saved_at_kind FROM favorites WHERE item_id = 'bbc-world:off-shelf-card'"
            ).fetchone()
        self.assertIsNone(row['saved_at'])
        self.assertEqual(row['saved_at_kind'], 'imported')

        # Cross-type non-hot item_id uniqueness: saving bbc-world:off-shelf-card as news hits existing legacy row
        st, _, dup_save = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/ops/save',
            cookie=self.cookie,
            body={'op_id': 'op-cross-type', 'item_type': 'news', 'item_id': 'bbc-world:off-shelf-card'},
        )
        self.assertEqual(st, 200)
        self.assertTrue(dup_save['already_saved'])

        # Malformed JSON rejected
        malformed_bytes = (FIXTURE_DIR / 'imports' / 'malformed_favorites.txt').read_bytes()
        st, _, err = self.harness.json_request(
            'POST', f'{API_PREFIX}/import/commit', cookie=self.cookie, raw_body=malformed_bytes
        )
        self.assertEqual(st, 400)
        self.assertEqual(err['error'], 'INVALID_JSON')

        # >2000 items rejected
        st, _, too_many = self.harness.json_request(
            'POST',
            f'{API_PREFIX}/import/commit',
            cookie=self.cookie,
            body={'items': [f'id-{i}' for i in range(2001)]},
        )
        self.assertEqual(st, 400)
        self.assertEqual(too_many['error'], 'IMPORT_LIMIT_EXCEEDED')

        # >5 MiB payload rejected with 413
        oversized = b'{"items":["' + (b'a' * (5 * 1024 * 1024 + 10)) + b'"]}'
        st, _, too_big = self.harness.json_request(
            'POST', f'{API_PREFIX}/import/commit', cookie=self.cookie, raw_body=oversized
        )
        self.assertEqual(st, 413)
        self.assertEqual(too_big['error'], 'PAYLOAD_TOO_LARGE')


class FavServerS6RedTeamTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_s6_path_traversal_symlink_escape_and_malicious_media_rejected(self) -> None:
        # Build a hostile copy of site_live containing traversal, symlink escape, and malicious media
        hostile_site = self.tmp_dir / 'hostile_site'
        shutil.copytree(FIXTURE_DIR / 'site_live', hostile_site)
        rebang = hostile_site / 'rebang'

        secret_outside = self.tmp_dir / 'outside_secret.png'
        secret_outside.write_bytes((FIXTURE_DIR / 'media_samples' / 'valid_2x3.png').read_bytes())

        # Symlink inside rebang/media pointing outside
        os.symlink(secret_outside, rebang / 'media' / 's1' / 'escape_link.png')
        # Copy malicious media samples into rebang/media/s1/
        for name in ('malicious_html_as_png.png', 'malicious_svg_as_webp.webp', 'oversized_dim_9000x9000.png'):
            shutil.copy2(FIXTURE_DIR / 'media_samples' / name, rebang / 'media' / 's1' / name)

        # Inject a traversal entry in id-index.json + an item referencing hostile media paths
        idx_path = rebang / 'data' / 'id-index.json'
        idx = json.loads(idx_path.read_text(encoding='utf-8'))
        idx['evil:traversal'] = '../../outside_secret.png'
        idx['evil:hostile-media'] = 'channel/tech-ai/page-1.json'
        idx_path.write_text(json.dumps(idx), encoding='utf-8')

        page_path = rebang / 'data' / 'channel' / 'tech-ai' / 'page-1.json'
        page = json.loads(page_path.read_text(encoding='utf-8'))
        page['items'].append({
            'id': 'evil:hostile-media',
            'kind': 'news',
            'channel': 'tech-ai',
            'source_id': 'evil-src',
            'source_name': 'Evil Src',
            'title': 'Hostile Media Test',
            'summary': 'Summary',
            'body': 'Body text',
            'blocks': [
                {'type': 'p', 'text': 'Body text'},
                {'type': 'img', 'src': '../../outside_secret.png', 'alt': 'traversal'},
                {'type': 'img', 'src': 'media/s1/escape_link.png', 'alt': 'symlink'},
                {'type': 'img', 'src': 'media/s1/malicious_html_as_png.png', 'alt': 'html'},
                {'type': 'img', 'src': 'media/s1/malicious_svg_as_webp.webp', 'alt': 'svg'},
                {'type': 'img', 'src': 'media/s1/oversized_dim_9000x9000.png', 'alt': 'bomb'},
                {'type': 'img', 'src': 'javascript:alert(1)', 'alt': 'js-uri'},
            ],
            'url': 'javascript:alert(1)',
            'published_at': '2026-12-23T12:00:00+08:00',
        })
        page_path.write_text(json.dumps(page), encoding='utf-8')

        h = _FavTestHarness(self.tmp_dir / 'state', site_root=hostile_site, site_prev_root=None)
        try:
            _, cookie, _ = h.login()
            # Traversal target in id-index.json -> 410 NOT_IN_SITE
            st, _, gone = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie,
                body={'op_id': 'op-trav', 'item_type': 'news', 'item_id': 'evil:traversal'},
            )
            self.assertEqual(st, 410)
            self.assertEqual(gone['error'], 'NOT_IN_SITE')

            # Hostile media item: 0 images saved, all 6 rejected as invalid_format, javascript: URL stripped
            st, _, saved = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie,
                body={'op_id': 'op-hostile', 'item_type': 'news', 'item_id': 'evil:hostile-media'},
            )
            self.assertEqual(st, 200)
            self.assertEqual(saved['media_saved_count'], 0)
            self.assertEqual(saved['media_total_count'], 6)
            self.assertEqual(saved['canonical_url'], '')
            _, _, detail = h.json_request('GET', f'{API_PREFIX}/items/{saved["favorite_id"]}', cookie=cookie)
            self.assertTrue(all(m['status'] == 'invalid_format' for m in detail['media']))
        finally:
            h.close()

        # Also test symlinked rebang/ root itself is rejected by _RebangTreeHandle
        symlink_site = self.tmp_dir / 'symlink_site'
        symlink_site.mkdir()
        os.symlink(FIXTURE_DIR / 'site_live' / 'rebang', symlink_site / 'rebang')
        with self.assertRaises(OSError), _RebangTreeHandle(symlink_site):
            pass

    def test_s6_origin_content_type_method_guards_and_xff_spoof_resistance(self) -> None:
        h = _FavTestHarness(self.tmp_dir / 'state', rate_limit_per_ip=3, rate_limit_global=10)
        try:
            # Missing / forged Origin -> 403 ORIGIN_FORBIDDEN
            st, _, err = h.json_request(
                'POST',
                f'{API_PREFIX}/auth/login',
                body={'password': TEST_PASSWORD},
                origin='https://evil.example.test',
            )
            self.assertEqual(st, 403)
            self.assertEqual(err['error'], 'ORIGIN_FORBIDDEN')

            st, _, err = h.json_request(
                'POST', f'{API_PREFIX}/auth/login', body={'password': TEST_PASSWORD}, origin=None
            )
            self.assertEqual(st, 403)

            # Wrong Content-Type -> 415
            st, _, err = h.json_request(
                'POST',
                f'{API_PREFIX}/auth/login',
                body={'password': TEST_PASSWORD},
                content_type='text/plain',
            )
            self.assertEqual(st, 415)
            self.assertEqual(err['error'], 'UNSUPPORTED_MEDIA_TYPE')

            # GET logout forbidden -> 405
            st, _, _ = h.json_request('GET', f'{API_PREFIX}/auth/logout')
            self.assertEqual(st, 405)

            # Rotating X-Forwarded-For MUST NOT bypass rate limit for same X-Real-IP
            for attempt in range(3):
                st, _, err = h.json_request(
                    'POST',
                    f'{API_PREFIX}/auth/login',
                    body={'password': 'wrong-password'},
                    extra_headers={
                        'X-Real-IP': '198.51.100.10',
                        'X-Forwarded-For': f'203.0.113.{attempt + 1}',
                    },
                )
                self.assertEqual(st, 401)
                self.assertEqual(err['error'], 'AUTH_FAILED')

            # 4th attempt from same X-Real-IP (even with fresh XFF) -> 429 RATE_LIMITED
            st, _, err = h.json_request(
                'POST',
                f'{API_PREFIX}/auth/login',
                body={'password': TEST_PASSWORD},
                extra_headers={
                    'X-Real-IP': '198.51.100.10',
                    'X-Forwarded-For': '203.0.113.99',
                },
            )
            self.assertEqual(st, 429)
            self.assertEqual(err['error'], 'RATE_LIMITED')

            # K7: No account-level self-lockout! Legitimate owner on another X-Real-IP can still log in!
            st, cookie, _ = h.login(extra_headers={'X-Real-IP': '198.51.100.20'})
            self.assertEqual(st, 200)
            self.assertTrue(cookie)
        finally:
            h.close()

    def test_s6_auth_isolation_orphan_blob_export_ticket_and_log_redaction(self) -> None:
        h = _FavTestHarness(self.tmp_dir / 'state')
        try:
            # Anonymous /auth/status returns ONLY {"authenticated": False}
            st, hdrs, anon_status = h.json_request('GET', f'{API_PREFIX}/auth/status')
            self.assertEqual(st, 200)
            _assert_security_headers(self, hdrs)
            self.assertEqual(anon_status, {'authenticated': False})

            # Anonymous rejected everywhere else
            for path in (f'{API_PREFIX}/state', f'{API_PREFIX}/items', f'{API_PREFIX}/media/' + 'a' * 64):
                st, _, _ = h.json_request('GET', path)
                self.assertEqual(st, 401)

            # Login two distinct sessions
            _, cookie_a, _ = h.login(device_label='session-a')
            _, cookie_b, _ = h.login(device_label='session-b')

            # Save an item + insert an unreferenced orphan blob directly into media_blobs
            st, _, saved = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie_a,
                body={'op_id': 'op-s6-1', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 200)

            # Use unique bytes not referenced by any snapshot to test true orphan isolation
            orphan_bytes = b'GIF89a\x03\x00\x04\x00\x00\x00\x00orphan-blob;'
            orphan_sha = hashlib.sha256(orphan_bytes).hexdigest()
            with h.app.db.write_transaction() as conn:
                conn.execute(
                    'INSERT INTO media_blobs (sha256, mime, byte_size, width, height, data, created_at) '
                    "VALUES (?, 'image/gif', ?, 3, 4, ?, '2026-12-23T00:00:00Z')",
                    (orphan_sha, len(orphan_bytes), orphan_bytes),
                )
            # Direct request for unreferenced orphan blob MUST return 404
            st_orphan, _, _ = h.request('GET', f'{API_PREFIX}/media/{orphan_sha}', cookie=cookie_a)
            self.assertEqual(st_orphan, 404)

            # Export ticket: wrong password -> 401
            st, _, _ = h.json_request(
                'POST', f'{API_PREFIX}/export/ticket', cookie=cookie_a, body={'password': 'wrong'}
            )
            self.assertEqual(st, 401)

            # Export ticket issued to session A: session B cannot steal it (403)
            st, _, tk = h.json_request(
                'POST', f'{API_PREFIX}/export/ticket', cookie=cookie_a, body={'password': TEST_PASSWORD}
            )
            self.assertEqual(st, 200)
            st_steal, _, _ = h.request('GET', tk['download_url'], cookie=cookie_b)
            self.assertEqual(st_steal, 403)

            # Session A downloads successfully once, then second reuse is rejected (403)
            st_dl, dl_hdrs, zip_bytes = h.request('GET', tk['download_url'], cookie=cookie_a)
            self.assertEqual(st_dl, 200)
            _assert_security_headers(self, dl_hdrs)
            self.assertEqual(dl_hdrs['content-type'], 'application/zip')
            self.assertGreater(len(zip_bytes), 100)

            st_reuse, _, _ = h.request('GET', tk['download_url'], cookie=cookie_a)
            self.assertEqual(st_reuse, 403)

            # Expired ticket (>60s) is rejected (403)
            st, _, tk2 = h.json_request(
                'POST', f'{API_PREFIX}/export/ticket', cookie=cookie_a, body={'password': TEST_PASSWORD}
            )
            self.assertEqual(st, 200)
            h.clock.advance(61)
            st_exp, _, _ = h.request('GET', tk2['download_url'], cookie=cookie_a)
            self.assertEqual(st_exp, 403)

            # Log redaction check: ZERO password, cookie value, ticket value, article title, or URL in access logs!
            logs = h.log_buf.getvalue()
            self.assertNotIn(TEST_PASSWORD, logs)
            self.assertNotIn(cookie_a.split('=', 1)[1], logs)
            self.assertNotIn(tk['ticket'], logs)
            self.assertNotIn(saved['title'], logs)
            self.assertNotIn('example.test', logs)
            self.assertIn('/api/fav/v1/export/download/<ticket>', logs)
        finally:
            h.close()

    def test_s6_disk_guard_507_on_low_space_and_db_cap_and_permissions_check(self) -> None:
        # 1. Low disk reserve -> 507 DISK_GUARD_ACTIVE on writes, reads & logout still work
        available = [10 * 1024 * 1024 * 1024]  # start with 10 GiB
        h = _FavTestHarness(
            self.tmp_dir / 'state_dg',
            static_reserve_bytes=int(2.5 * 1024**3),
            free_bytes_fn=lambda _p: available[0],
        )
        try:
            _, cookie, _ = h.login()
            # Drop simulated free disk below 2.5 GiB
            available[0] = 1 * 1024 * 1024 * 1024
            st, _, err = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie,
                body={'op_id': 'op-dg', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 507)
            self.assertEqual(err['error'], 'DISK_GUARD_ACTIVE')
            self.assertEqual(err['reason'], 'insufficient_disk_reserve')

            # Status reports disk_guard.active=True and logout still succeeds
            st_s, _, status_doc = h.json_request('GET', f'{API_PREFIX}/auth/status', cookie=cookie)
            self.assertEqual(st_s, 200)
            self.assertTrue(status_doc['disk_guard']['active'])
            st_lo, _, _ = h.json_request('POST', f'{API_PREFIX}/auth/logout', cookie=cookie, body={})
            self.assertEqual(st_lo, 200)
        finally:
            h.close()

        # 2. DB cap reached -> login still succeeds (B6), while growth writes (ops/save) return 507
        h2 = _FavTestHarness(
            self.tmp_dir / 'state_cap',
            static_reserve_bytes=0,
            db_cap_bytes=1024,  # smaller than initialized empty sqlite file
        )
        try:
            st_login, cookie2, _ = h2.login()
            self.assertEqual(st_login, 200)
            st, _, err = h2.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie2,
                body={'op_id': 'op-cap-save', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 507)
            self.assertEqual(err['error'], 'DISK_GUARD_ACTIVE')
            self.assertEqual(err['reason'], 'db_cap_reached')
        finally:
            h2.close()

        # 3. Loose permissions (0644 on owner.json) rejected when enforce_permissions=True
        perm_dir = self.tmp_dir / 'perm_test'
        db_p = perm_dir / 'db' / 'favorites.sqlite3'
        auth_p = perm_dir / 'auth' / 'owner.json'
        db_p.parent.mkdir(parents=True, mode=0o700)
        os.chmod(db_p.parent, 0o700)
        write_owner_file(auth_p, TEST_PASSWORD, iterations=10_000)
        verify_private_storage_permissions(db_p, auth_p)
        os.chmod(auth_p, 0o644)
        with self.assertRaises(PermissionCheckError):
            verify_private_storage_permissions(db_p, auth_p)


class FavServerS7BackupExportUnixSocketAndAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_s7_unix_socket_delete_mode_online_backup_and_streaming_zip_export(self) -> None:
        h = _FavTestHarness(
            self.tmp_dir,
            cookie_name='__Host-sg_fav',
            cookie_secure=True,
            use_unix_socket=True,
        )
        try:
            # Verify Unix socket exists with 0660 mode
            st_sock = os.lstat(h.socket_path)
            self.assertTrue(stat.S_ISSOCK(st_sock.st_mode))
            self.assertEqual(stat.S_IMODE(st_sock.st_mode), 0o660)

            # Login over AF_UNIX and verify __Host-sg_fav cookie attributes
            st, hdrs, _ = h.json_request(
                'POST', f'{API_PREFIX}/auth/login', body={'password': TEST_PASSWORD, 'device_label': 'unix-e2e'}
            )
            self.assertEqual(st, 200)
            set_cookie = hdrs['set-cookie']
            self.assertTrue(set_cookie.startswith('__Host-sg_fav='))
            self.assertIn('HttpOnly', set_cookie)
            self.assertIn('Secure', set_cookie)
            self.assertIn('SameSite=Strict', set_cookie)
            self.assertIn('Path=/', set_cookie)
            cookie = set_cookie.split(';', 1)[0]

            # Verify DB stores only SHA-256(token), never raw cookie value
            raw_token = cookie.split('=', 1)[1]
            with h.app.db.read_connection() as conn:
                mode = conn.execute('PRAGMA journal_mode;').fetchone()[0]
                self.assertEqual(str(mode).lower(), 'delete')
                sess_rows = conn.execute('SELECT token_sha256 FROM sessions').fetchall()
            self.assertEqual(len(sess_rows), 1)
            self.assertEqual(sess_rows[0]['token_sha256'], hashlib.sha256(raw_token.encode('ascii')).hexdigest())
            self.assertNotEqual(sess_rows[0]['token_sha256'], raw_token)
            self.assertFalse((h.db_path.parent / (h.db_path.name + '-wal')).exists())
            self.assertFalse((h.db_path.parent / (h.db_path.name + '-shm')).exists())

            # Save S1 (5 images + orig) and a fallback card containing HTML angle brackets to test Markdown escaping
            st, _, s1 = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie,
                body={'op_id': 'op-u1', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 200)
            st, _, xss_fb = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie,
                body={
                    'op_id': 'op-u2',
                    'item_type': 'news',
                    'item_id': 'custom:xss-escape-check',
                    'fallback_card': {
                        'title': '<script>alert(1)</script> 安全标题',
                        'summary': '<img src=x onerror=alert(1)> 摘要',
                        'url': 'https://example.test/safe-article',
                    },
                },
            )
            self.assertEqual(st, 200)

            # Online Connection.backup() in DELETE mode + integrity/FK check
            backup_path = self.tmp_dir / 'backup' / 'favorites-backup.sqlite3'
            backup_info = h.app.db.backup_to(backup_path)
            self.assertTrue(backup_info['integrity_ok'])
            self.assertTrue(backup_info['foreign_keys_ok'])
            self.assertEqual(backup_info['server_rev'], 2)

            bconn = sqlite3.connect(str(backup_path))
            try:
                fav_cnt = bconn.execute('SELECT COUNT(*) FROM favorites').fetchone()[0]
                blob_cnt = bconn.execute('SELECT COUNT(*) FROM media_blobs').fetchone()[0]
                self.assertEqual(fav_cnt, 2)
                self.assertEqual(blob_cnt, 5)
            finally:
                bconn.close()

            # Streaming ZIP export over Unix Socket
            st, _, tk = h.json_request(
                'POST', f'{API_PREFIX}/export/ticket', cookie=cookie, body={'password': TEST_PASSWORD}
            )
            self.assertEqual(st, 200)
            st, _, zip_raw = h.request('GET', tk['download_url'], cookie=cookie)
            self.assertEqual(st, 200)

            with zipfile.ZipFile(io.BytesIO(zip_raw), 'r') as zf:
                self.assertIsNone(zf.testzip())
                names = set(zf.namelist())
                self.assertIn('manifest.json', names)
                self.assertIn('favorites.json', names)
                self.assertIn(f'markdown/{s1["favorite_id"]}.md', names)
                self.assertIn(f'markdown/{xss_fb["favorite_id"]}.md', names)

                manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
                self.assertEqual(manifest['counts']['total_favorites'], 2)
                self.assertEqual(manifest['counts']['active'], 2)
                self.assertEqual(manifest['counts']['media_blobs'], 5)

                md_xss = zf.read(f'markdown/{xss_fb["favorite_id"]}.md').decode('utf-8')
                self.assertNotIn('<script>', md_xss)
                self.assertIn('&lt;script&gt;', md_xss)
                self.assertNotIn('<img ', md_xss)

                # Verify zero password hash, raw token, or session hash leaked anywhere in ZIP
                all_text = zf.read('manifest.json') + zf.read('favorites.json') + md_xss.encode('utf-8')
                self.assertNotIn(TEST_PASSWORD.encode('utf-8'), all_text)
                self.assertNotIn(raw_token.encode('utf-8'), all_text)
                self.assertNotIn(b'pbkdf2_sha256', all_text)

                media_files = [n for n in names if n.startswith('media/')]
                self.assertEqual(len(media_files), 5)
                for mf in media_files:
                    self.assertIsNotNone(parse_image_header(zf.read(mf)))
        finally:
            h.close()

    def test_cli_passwd_and_init_db_subcommands(self) -> None:
        auth_path = self.tmp_dir / 'cli_auth' / 'owner.json'
        db_path = self.tmp_dir / 'cli_db' / 'favorites.sqlite3'
        old_stdin = os.sys.stdin
        try:
            os.sys.stdin = io.StringIO(TEST_PASSWORD + '\n')
            rc = cli.main(['passwd', '--auth-path', str(auth_path), '--password-stdin', '--iterations', '10000'])
            self.assertEqual(rc, 0)
        finally:
            os.sys.stdin = old_stdin

        rc2 = cli.main(['init-db', '--db-path', str(db_path), '--auth-path', str(auth_path)])
        self.assertEqual(rc2, 0)
        self.assertEqual(stat.S_IMODE(os.lstat(auth_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.lstat(db_path).st_mode), 0o600)

    def test_python310_stdlib_compatibility_and_zero_network_client_imports(self) -> None:
        """Static AST audit enforcing DO Python 3.10.12 compatibility and zero outbound HTTP clients."""
        forbidden_modules = {
            'tomllib',
            'urllib.request',
            'http.client',
            'requests',
            'httpx',
            'aiohttp',
            'PIL',
            'Pillow',
        }
        forbidden_typing_or_enum_names = {'StrEnum', 'NotRequired', 'Self', 'TaskGroup', 'UTC'}

        py_files = sorted(FAV_SERVER_DIR.glob('*.py'))
        self.assertGreaterEqual(len(py_files), 8)
        for path in py_files:
            source = path.read_text(encoding='utf-8')
            tree = ast.parse(source, filename=str(path), feature_version=(3, 10))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name, forbidden_modules, f'forbidden import {alias.name} in {path.name}')
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ''
                    self.assertNotIn(mod, forbidden_modules, f'forbidden import from {mod} in {path.name}')
                    for alias in node.names:
                        self.assertNotIn(
                            alias.name,
                            forbidden_typing_or_enum_names,
                            f'Python 3.11+ only symbol {alias.name} in {path.name}',
                        )
                elif isinstance(node, ast.Attribute) and node.attr == 'UTC':
                    self.fail(f'Python 3.11+ only attribute .UTC used in {path.name}')

    def test_sanitize_http_url_edge_cases(self) -> None:
        self.assertEqual(sanitize_http_url('https://example.test/path?a=1'), 'https://example.test/path?a=1')
        self.assertEqual(sanitize_http_url('http://example.test:8080/a'), 'http://example.test:8080/a')
        for bad in (
            'javascript:alert(1)',
            'data:text/html,<script>alert(1)</script>',
            'vbscript:msgbox(1)',
            'file:///etc/passwd',
            'https://user:pass@example.test/',
            'https://example.test:0/',
            'https://example.test/a\nb',
            'https://example.test\\evil',
            '',
            None,
        ):
            self.assertEqual(sanitize_http_url(bad), '', f'must reject unsafe URL {bad!r}')

    def test_transient_enoent_retry_and_no_partial_snapshot(self) -> None:
        """If tree raises transient ENOENT once mid-read, SiteReader retries cleanly and succeeds."""
        cfg = FavConfig(
            db_path=self.tmp_dir / 'db.sqlite3',
            auth_path=self.tmp_dir / 'owner.json',
            site_root=FIXTURE_DIR / 'site_live',
            site_prev_root=None,
            enforce_permissions=False,
        )
        reader = SiteReader(cfg)
        orig_read_once = reader._read_item_once
        calls = [0]

        def flaky_read_once(tree_root, source_label, item_id, *, now_iso):
            calls[0] += 1
            if calls[0] == 1:
                from rebang.fav_server.site_reader import _TransientTreeError
                raise _TransientTreeError('simulated news-sync swap')
            return orig_read_once(tree_root, source_label, item_id, now_iso=now_iso)

        reader._read_item_once = flaky_read_once  # type: ignore[method-assign]
        snap = reader.read_item('mit-news-ai:s1-translated-long', now_iso='2026-12-23T14:00:00Z')
        self.assertIsNotNone(snap)
        self.assertEqual(calls[0], 2)
        self.assertEqual(snap.media_saved_count, 5)


def _make_valid_png_with_size(target_bytes: int) -> bytes:
    """Create a valid PNG header padded to target_bytes for deterministic db_cap tests."""
    import struct
    hdr = b'\x89PNG\r\n\x1a\n' + struct.pack('>I4sII5B', 13, b'IHDR', 16, 16, 8, 2, 0, 0, 0) + b'\x00\x00\x00\x00'
    pad_len = max(0, target_bytes - len(hdr))
    return hdr + (b'\x00' * pad_len)


class FavServerR1BlockersB1ToB9Tests(unittest.TestCase):
    """Targeted regression and boundary tests closing every R1 blocker B1-B9."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_b1_orig_body_and_texts_preserved_and_invalid_body_marked_missing(self) -> None:
        import sys

        site_dir = self.tmp_dir / 'site_b1'
        shutil.copytree(FIXTURE_DIR / 'site_live', site_dir)
        rebang = site_dir / 'rebang'
        meta = json.loads((rebang / 'data' / 'meta.json').read_text(encoding='utf-8'))

        # Build a body-only orig payload matching rebang.chinese_news.orig_text_payload() (Python 3.10 safe)
        src_body_item = {
            'id': 'x-real:b1-body-orig',
            'kind': 'post',
            'source_id': 'x-real',
            'source_name': 'Real X',
            'title': '',
            'summary': 'English original summary for B1 body item.',
            'body': 'Full English original body paragraph that must never be dropped.',
            'url': 'https://example.test/x/b1-body',
            'published_at': '2026-12-23T13:00:00+08:00',
            'lang': 'en',
        }
        pub_body_item = {
            **src_body_item,
            'summary': '中文译文摘要',
            'body': '中文译文正文。',
            'translated': True,
            'translation': {'title': '', 'summary': '中文译文摘要', 'engine': 'deepseek-flash', 'label': '机器翻译'},
            'blogger': {'platform': 'x', 'handle': 'real', 'display_name': 'Real X'},
        }
        orig_body_payload = {
            'v': 1,
            'id': pub_body_item['id'],
            'summary': src_body_item['summary'],
            'body': src_body_item['body'],
        }
        if sys.version_info >= (3, 11):
            from rebang.chinese_news import orig_text_payload
            self.assertEqual(orig_text_payload(src_body_item, pub_body_item), orig_body_payload)
        self.assertIn('body', orig_body_payload)
        canonical_body = json.dumps(orig_body_payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        orig_body_ref = hashlib.sha256(f"{pub_body_item['id']}\0{canonical_body}".encode()).hexdigest()[:32]
        pub_body_item['orig_ref'] = orig_body_ref
        (rebang / 'data' / 'orig' / f'{orig_body_ref}.json').write_text(canonical_body, encoding='utf-8')

        # Build an invalid orig file where body is non-string (int) -> must be rejected as orig_status='missing'
        bad_id = 'x-real:b1-bad-orig-body'
        bad_orig_raw = json.dumps({'v': 1, 'id': bad_id, 'body': 12345}, sort_keys=True, separators=(',', ':'))
        bad_orig_ref = hashlib.sha256(f'{bad_id}\0{bad_orig_raw}'.encode()).hexdigest()[:32]
        (rebang / 'data' / 'orig' / f'{bad_orig_ref}.json').write_text(bad_orig_raw, encoding='utf-8')
        bad_pub_item = {
            **pub_body_item,
            'id': bad_id,
            'orig_ref': bad_orig_ref,
        }

        x_page_path = rebang / 'data' / 'blogger' / 'x' / 'all' / 'page-1.json'
        x_page = json.loads(x_page_path.read_text(encoding='utf-8'))
        x_page['items'].extend([pub_body_item, bad_pub_item])
        x_page_path.write_text(json.dumps(x_page, ensure_ascii=False), encoding='utf-8')

        idx_path = rebang / 'data' / 'id-index.json'
        idx = json.loads(idx_path.read_text(encoding='utf-8'))
        idx[pub_body_item['id']] = 'blogger/x/all/page-1.json'
        idx[bad_id] = 'blogger/x/all/page-1.json'
        idx_path.write_text(json.dumps(idx, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(meta['schema'], 'rebang.site-meta/1')

        h = _FavTestHarness(self.tmp_dir / 'state_b1', site_root=site_dir, site_prev_root=None)
        try:
            _, cookie, _ = h.login()
            # 1. Fixture S2 (body-based orig) + real orig_text_payload body item + S1 (texts-based orig)
            st, _, s2 = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b1-s2', 'item_type': 'post', 'item_id': 'x-karpathy:s2-x-remote-images'},
            )
            self.assertEqual(st, 200)
            self.assertEqual(s2['orig_status'], 'saved')
            _, _, s2_det = h.json_request('GET', f'{API_PREFIX}/items/{s2["favorite_id"]}', cookie=cookie)
            self.assertIn('minimal training loop', s2_det['payload']['orig']['body'].lower())

            st, _, body_saved = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b1-body', 'item_type': 'post', 'item_id': pub_body_item['id']},
            )
            self.assertEqual(st, 200)
            self.assertEqual(body_saved['orig_status'], 'saved')
            _, _, body_det = h.json_request('GET', f'{API_PREFIX}/items/{body_saved["favorite_id"]}', cookie=cookie)
            self.assertEqual(body_det['payload']['orig']['body'], src_body_item['body'])

            st, _, texts_saved = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b1-texts', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 200)
            self.assertEqual(texts_saved['orig_status'], 'saved')

            # Non-string orig.body must be marked missing, never saved
            st, _, bad_saved = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b1-bad', 'item_type': 'post', 'item_id': bad_id},
            )
            self.assertEqual(st, 200)
            self.assertEqual(bad_saved['orig_status'], 'missing')
            _, _, bad_det = h.json_request('GET', f'{API_PREFIX}/items/{bad_saved["favorite_id"]}', cookie=cookie)
            self.assertNotIn('orig', bad_det['payload'])

            # Markdown export must contain BOTH body-form and texts-form originals
            _, _, tk = h.json_request(
                'POST', f'{API_PREFIX}/export/ticket', cookie=cookie, body={'password': TEST_PASSWORD}
            )
            _, _, zbytes = h.request('GET', tk['download_url'], cookie=cookie)
            with zipfile.ZipFile(io.BytesIO(zbytes), 'r') as zf:
                md_body = zf.read(f'markdown/{body_saved["favorite_id"]}.md').decode('utf-8')
                md_texts = zf.read(f'markdown/{texts_saved["favorite_id"]}.md').decode('utf-8')
            self.assertIn('Full English original body paragraph', md_body)
            self.assertIn('low\\-power inference architecture', md_texts.lower() if '\\-' in md_texts else md_texts.lower().replace('-', '\\-'))
            self.assertIn('## 原文', md_body)
            self.assertIn('## 原文', md_texts)
        finally:
            h.close()

    def test_b2_prev_tree_deleted_mid_read_never_saves_partial_snapshot(self) -> None:
        # Prepare an empty live tree + rich prev tree containing an item with 2 images + orig
        live_dir = self.tmp_dir / 'live_empty'
        shutil.copytree(FIXTURE_DIR / 'site_live', live_dir)
        # Remove S1 from live so reader must fall back to prev
        live_idx_p = live_dir / 'rebang' / 'data' / 'id-index.json'
        live_idx = json.loads(live_idx_p.read_text(encoding='utf-8'))
        live_idx.pop('mit-news-ai:s1-translated-long', None)
        live_idx_p.write_text(json.dumps(live_idx), encoding='utf-8')

        for stage in ('after_page_json', 'after_first_image', 'before_orig'):
            with self.subTest(stage=stage):
                case_dir = self.tmp_dir / f'b2_{stage}'
                prev_dir = case_dir / 'prev'
                shutil.copytree(FIXTURE_DIR / 'site_live', prev_dir)
                h = _FavTestHarness(case_dir / 'state', site_root=live_dir, site_prev_root=prev_dir)
                try:
                    _, cookie, _ = h.login()
                    orig_read_file = _RebangTreeHandle.read_file_segments
                    seen_imgs = [0]
                    deleted = [False]

                    def deleting_read_file(
                        handle_self,
                        segments,
                        *,
                        max_bytes,
                        _prev=prev_dir,
                        _stage=stage,
                        _deleted=deleted,
                        _seen=seen_imgs,
                        _orig=orig_read_file,
                    ):
                        is_prev = handle_self.tree_root.resolve() == _prev.resolve()
                        if is_prev and not _deleted[0] and (
                            (_stage == 'after_page_json' and segments[0] == 'media')
                            or (_stage == 'before_orig' and segments[:2] == ('data', 'orig'))
                        ):
                            shutil.rmtree(_prev)
                            _deleted[0] = True
                        data = _orig(handle_self, segments, max_bytes=max_bytes)
                        if is_prev and not _deleted[0] and _stage == 'after_first_image' and segments[0] == 'media':
                            _seen[0] += 1
                            if _seen[0] == 1:
                                shutil.rmtree(_prev)
                                _deleted[0] = True
                        return data

                    _RebangTreeHandle.read_file_segments = deleting_read_file  # type: ignore[method-assign]
                    try:
                        st, _, res = h.json_request(
                            'POST',
                            f'{API_PREFIX}/ops/save',
                            cookie=cookie,
                            body={'op_id': f'op-b2-{stage}', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
                        )
                    finally:
                        _RebangTreeHandle.read_file_segments = orig_read_file  # type: ignore[method-assign]

                    self.assertTrue(deleted[0], f'stage {stage} did not trigger real rmtree')
                    self.assertEqual(st, 410, f'stage {stage} must abort without saving partial snapshot, got {res}')
                    self.assertEqual(res['error'], 'NOT_IN_SITE')
                    with h.app.db.read_connection() as conn:
                        cnt = conn.execute('SELECT COUNT(*) FROM favorites').fetchone()[0]
                    self.assertEqual(cnt, 0)
                finally:
                    h.close()

        # Intact tree with existing parent media/s7/ dir and genuinely missing single image STILL reports missing_in_site
        intact_live = self.tmp_dir / 'b2_intact_live'
        shutil.copytree(FIXTURE_DIR / 'site_live', intact_live)
        (intact_live / 'rebang' / 'media' / 's7').mkdir(parents=True, exist_ok=True)
        h_intact = _FavTestHarness(self.tmp_dir / 'b2_intact', site_root=intact_live, site_prev_root=None)
        try:
            _, cookie, _ = h_intact.login()
            st, _, mom = h_intact.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b2-intact', 'item_type': 'post', 'item_id': 'weibo-1560906700:s7-media-only-missing'},
            )
            self.assertEqual(st, 200)
            self.assertEqual(mom['completeness'], 'media_only_missing')
            _, _, det = h_intact.json_request('GET', f'{API_PREFIX}/items/{mom["favorite_id"]}', cookie=cookie)
            self.assertEqual(det['media'][0]['status'], 'missing_in_site')
        finally:
            h_intact.close()

    def test_b2_half_deleted_media_and_orig_dirs_and_concurrent_rmtree_never_save_partial(self) -> None:
        # Prepare empty live tree so all reads fall back to prev
        live_dir = self.tmp_dir / 'b2_half_live'
        shutil.copytree(FIXTURE_DIR / 'site_live', live_dir)
        live_idx_p = live_dir / 'rebang' / 'data' / 'id-index.json'
        live_idx = json.loads(live_idx_p.read_text(encoding='utf-8'))
        live_idx.pop('mit-news-ai:s1-translated-long', None)
        live_idx_p.write_text(json.dumps(live_idx), encoding='utf-8')

        # 1. Half-deleted prev: media/ removed while meta.json & id-index.json remain intact -> MUST NOT save!
        for deleted_subdir in ('media', 'data/orig'):
            with self.subTest(deleted_subdir=deleted_subdir):
                case_dir = self.tmp_dir / f'b2_half_{deleted_subdir.replace("/", "_")}'
                prev_dir = case_dir / 'prev'
                shutil.copytree(FIXTURE_DIR / 'site_live', prev_dir)
                shutil.rmtree(prev_dir / 'rebang' / deleted_subdir)
                self.assertTrue((prev_dir / 'rebang' / 'data' / 'meta.json').is_file())
                self.assertTrue((prev_dir / 'rebang' / 'data' / 'id-index.json').is_file())

                h = _FavTestHarness(case_dir / 'state', site_root=live_dir, site_prev_root=prev_dir)
                try:
                    _, cookie, _ = h.login()
                    st, _, res = h.json_request(
                        'POST',
                        f'{API_PREFIX}/ops/save',
                        cookie=cookie,
                        body={'op_id': f'op-b2-half-{deleted_subdir}', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
                    )
                    self.assertEqual(st, 410, f'half-deleted {deleted_subdir} must return 410, got {res}')
                    self.assertEqual(res['error'], 'NOT_IN_SITE')
                    with h.app.db.read_connection() as conn:
                        cnt = conn.execute('SELECT COUNT(*) FROM favorites').fetchone()[0]
                    self.assertEqual(cnt, 0)
                finally:
                    h.close()

        # 2. Real concurrent reverse-ordered shutil.rmtree (deletes media/s1 before f0..f499 and before data/)
        src = self.tmp_dir / 'b2_race_src'
        shutil.copytree(FIXTURE_DIR / 'site_live', src)
        for i in range(600):
            (src / 'rebang' / 'media' / f'f{i:04d}.jpg').write_bytes(b'x')

        real_scandir = os.scandir

        class _ReverseScandir:
            def __init__(self, it) -> None:
                self._it = it
                self._entries = sorted(it, key=lambda e: e.name, reverse=True)

            def __iter__(self):
                return iter(self._entries)

            def __enter__(self):
                return self

            def __exit__(self, *args) -> None:
                self._it.close()

            def close(self) -> None:
                self._it.close()

        partial_snapshots = 0
        for run_idx in range(3):
            race_prev = self.tmp_dir / f'b2_race_prev_{run_idx}'
            shutil.copytree(src, race_prev)
            reader = SiteReader(FavConfig(
                db_path=self.tmp_dir / 'race_db',
                auth_path=self.tmp_dir / 'race_auth',
                site_root=race_prev,
                enforce_permissions=False,
            ))
            os.scandir = lambda p='.': _ReverseScandir(real_scandir(p))  # type: ignore[assignment]
            try:
                deleter = threading.Thread(target=shutil.rmtree, args=(race_prev,))
                deleter.start()
                while deleter.is_alive():
                    snap = reader.read_item('mit-news-ai:s1-translated-long', now_iso='2026-12-24T00:00:00Z')
                    if snap is not None and (snap.media_saved_count != 5 or snap.orig_status != 'saved'):
                        partial_snapshots += 1
                deleter.join(timeout=10.0)
            finally:
                os.scandir = real_scandir  # type: ignore[assignment]
        self.assertEqual(partial_snapshots, 0, f'detected {partial_snapshots} partial snapshots during concurrent rmtree')

    def test_b2_sibling_media_subdir_deleted_and_concurrent_rmtree_never_save_partial(self) -> None:
        # Production-like nested sibling layout: media/x/ (item images) alongside media/weibo/ (sibling dir)
        src = self.tmp_dir / 'b2_sib_src'
        shutil.copytree(FIXTURE_DIR / 'site_live', src)
        media_dir = src / 'rebang' / 'media'
        shutil.move(str(media_dir / 's1'), str(media_dir / 'x'))
        for json_file in (src / 'rebang' / 'data').rglob('*.json'):
            if 'orig' in json_file.parts:
                continue
            json_file.write_text(
                json_file.read_text(encoding='utf-8').replace('"media/s1/', '"media/x/'),
                encoding='utf-8',
            )
        sibling_dir = media_dir / 'weibo'
        sibling_dir.mkdir(parents=True, exist_ok=True)
        for i in range(2500):
            (sibling_dir / f'{i:06d}.webp').write_bytes(b'x')

        # Empty live tree (item only in prev)
        live_dir = self.tmp_dir / 'b2_sib_live'
        shutil.copytree(src, live_dir, ignore=shutil.ignore_patterns('weibo'))
        live_idx_p = live_dir / 'rebang' / 'data' / 'id-index.json'
        live_idx = json.loads(live_idx_p.read_text(encoding='utf-8'))
        live_idx.pop('mit-news-ai:s1-translated-long', None)
        live_idx_p.write_text(json.dumps(live_idx), encoding='utf-8')

        # 1. Static half-deleted prev: delete media/x/ while media/, media/weibo/, meta.json remain intact -> 410, 0 rows
        prev_static = self.tmp_dir / 'b2_sib_prev_static'
        shutil.copytree(src, prev_static)
        shutil.rmtree(prev_static / 'rebang' / 'media' / 'x')
        self.assertTrue((prev_static / 'rebang' / 'media' / 'weibo').is_dir())
        self.assertTrue((prev_static / 'rebang' / 'data' / 'meta.json').is_file())

        h = _FavTestHarness(self.tmp_dir / 'b2_sib_state', site_root=live_dir, site_prev_root=prev_static)
        try:
            _, cookie, _ = h.login()
            st, _, res = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie,
                body={'op_id': 'op-b2-sib-static', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 410, f'missing target parent media/x/ must abort with 410, got {res}')
            self.assertEqual(res['error'], 'NOT_IN_SITE')
            with h.app.db.read_connection() as conn:
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM favorites').fetchone()[0], 0)
        finally:
            h.close()

        # 2. Real concurrent reverse-ordered shutil.rmtree (deletes media/x/ first, then spends time on media/weibo/)
        real_scandir = os.scandir

        class _ReverseScandir:
            def __init__(self, it) -> None:
                self._it = it
                self._entries = sorted(it, key=lambda e: e.name, reverse=True)

            def __iter__(self):
                return iter(self._entries)

            def __enter__(self):
                return self

            def __exit__(self, *args) -> None:
                self._it.close()

            def close(self) -> None:
                self._it.close()

        partial_snapshots = 0
        for run_idx in range(4):
            race_tree = self.tmp_dir / f'b2_sib_race_{run_idx}'
            shutil.copytree(src, race_tree)
            reader = SiteReader(FavConfig(
                db_path=self.tmp_dir / 'sib_race_db',
                auth_path=self.tmp_dir / 'sib_race_auth',
                site_root=race_tree,
                enforce_permissions=False,
            ))
            os.scandir = lambda p='.': _ReverseScandir(real_scandir(p))  # type: ignore[assignment]
            try:
                deleter = threading.Thread(target=shutil.rmtree, args=(race_tree,))
                deleter.start()
                while deleter.is_alive():
                    snap = reader.read_item('mit-news-ai:s1-translated-long', now_iso='2026-12-24T00:00:00Z')
                    if snap is not None and (snap.media_saved_count != 5 or snap.orig_status != 'saved'):
                        partial_snapshots += 1
                deleter.join(timeout=15.0)
            finally:
                os.scandir = real_scandir  # type: ignore[assignment]
        self.assertEqual(partial_snapshots, 0, f'detected {partial_snapshots} partial snapshots with sibling subdirs')

    def test_b2_intact_parent_dir_single_missing_file_marks_missing_in_site(self) -> None:
        # Intact tree where parent media/x/ exists alongside media/weibo/, and ONLY cover.png is missing
        tree = self.tmp_dir / 'b2_single_missing_tree'
        shutil.copytree(FIXTURE_DIR / 'site_live', tree)
        media_dir = tree / 'rebang' / 'media'
        shutil.move(str(media_dir / 's1'), str(media_dir / 'x'))
        (media_dir / 'weibo').mkdir(parents=True, exist_ok=True)
        for json_file in (tree / 'rebang' / 'data').rglob('*.json'):
            if 'orig' in json_file.parts:
                continue
            json_file.write_text(
                json_file.read_text(encoding='utf-8').replace('"media/s1/', '"media/x/'),
                encoding='utf-8',
            )
        # Remove only the single cover file while keeping parent directory media/x/ intact
        (media_dir / 'x' / 'cover.png').unlink()

        h = _FavTestHarness(self.tmp_dir / 'b2_single_missing_state', site_root=tree, site_prev_root=None)
        try:
            _, cookie, _ = h.login()
            st, _, saved = h.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie,
                body={'op_id': 'op-b2-single-missing', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 200)
            self.assertEqual(saved['completeness'], 'full_body')
            self.assertEqual(saved['orig_status'], 'saved')
            self.assertEqual((saved['media_saved_count'], saved['media_total_count']), (4, 5))
            _, _, det = h.json_request('GET', f'{API_PREFIX}/items/{saved["favorite_id"]}', cookie=cookie)
            cover_rows = [m for m in det['media'] if m['role'] == 'cover']
            self.assertEqual(len(cover_rows), 1)
            self.assertEqual(cover_rows[0]['status'], 'missing_in_site')
        finally:
            h.close()

    def test_b3_telegram_tg_media_single_multi_video_preview_and_cover_dedup(self) -> None:
        site_dir = self.tmp_dir / 'site_b3'
        shutil.copytree(FIXTURE_DIR / 'site_live', site_dir)
        rebang = site_dir / 'rebang'
        meta = json.loads((rebang / 'data' / 'meta.json').read_text(encoding='utf-8'))

        tg_dir = rebang / 'data' / 'blogger' / 'telegram' / 'all'
        tg_dir.mkdir(parents=True, exist_ok=True)
        tg_items = [
            # 1. Single local tg.media matching cover URL -> deduplicated to 1/1
            {
                'id': 'tg:b3-single-dedup',
                'kind': 'post',
                'source_id': 'telegram-test',
                'source_name': 'TG Test',
                'title': '单图去重',
                'summary': '封面与 tg.media 首图同址',
                'body': '单图正文',
                'image': {'url': 'media/s1/cover.png'},
                'tg': {'media': [{'type': 'image', 'url': 'media/s1/cover.png'}]},
                'url': 'https://example.test/tg/1',
                'published_at': '2026-12-23T12:00:00+08:00',
                'blogger': {'platform': 'telegram', 'handle': 'tgtest', 'display_name': 'TG Test'},
            },
            # 2. 1 local cover + 5 remote tg.media images -> 1 saved + 5 remote_not_fetched = 1/6
            {
                'id': 'tg:b3-album-1local-5remote',
                'kind': 'post',
                'source_id': 'telegram-test',
                'source_name': 'TG Test',
                'title': '电报六图相册',
                'summary': '1 张本站封面 + 5 张外链图',
                'body': '多图正文',
                'image': {'url': 'media/s1/cover.png'},
                'tg': {
                    'media': [
                        {'type': 'image', 'url': f'https://example.test/tg/album-{i}.jpg'}
                        for i in range(1, 6)
                    ],
                },
                'url': 'https://example.test/tg/2',
                'published_at': '2026-12-23T12:01:00+08:00',
                'blogger': {'platform': 'telegram', 'handle': 'tgtest', 'display_name': 'TG Test'},
            },
            # 3. tg.media video with preview_url + remote image
            {
                'id': 'tg:b3-video-preview',
                'kind': 'post',
                'source_id': 'telegram-test',
                'source_name': 'TG Test',
                'title': '电报视频贴',
                'summary': '含视频封面预览图',
                'body': '视频说明',
                'tg': {
                    'media': [
                        {'type': 'video', 'url': 'https://example.test/tg/vid.mp4', 'preview_url': 'https://example.test/tg/vid-thumb.jpg'},
                        {'type': 'image', 'url': 'media/s1/fig-1.jpg'},
                    ],
                },
                'url': 'https://example.test/tg/3',
                'published_at': '2026-12-23T12:02:00+08:00',
                'blogger': {'platform': 'telegram', 'handle': 'tgtest', 'display_name': 'TG Test'},
            },
        ]
        (tg_dir / 'page-1.json').write_text(json.dumps({
            'schema': 'rebang.page/1',
            'platform': 'telegram',
            'key': 'all',
            'built_at': meta['built_at'],
            'blogger_revision': meta['blogger_revision'],
            'page': 1,
            'pages': 1,
            'total': len(tg_items),
            'has_more': False,
            'items': tg_items,
        }, ensure_ascii=False), encoding='utf-8')

        idx_path = rebang / 'data' / 'id-index.json'
        idx = json.loads(idx_path.read_text(encoding='utf-8'))
        for it in tg_items:
            idx[it['id']] = 'blogger/telegram/all/page-1.json'
        idx_path.write_text(json.dumps(idx, ensure_ascii=False), encoding='utf-8')

        h = _FavTestHarness(self.tmp_dir / 'state_b3', site_root=site_dir, site_prev_root=None)
        try:
            _, cookie, _ = h.login()
            # Case 1: cover == tg.media[0] deduplicated -> 1/1
            st, _, r1 = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b3-1', 'item_type': 'post', 'item_id': 'tg:b3-single-dedup'},
            )
            self.assertEqual(st, 200)
            self.assertEqual((r1['media_saved_count'], r1['media_total_count']), (1, 1))

            # Case 2: 1 local cover + 5 remote tg.media -> 1/6, 5 remote_not_fetched
            st, _, r2 = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b3-2', 'item_type': 'post', 'item_id': 'tg:b3-album-1local-5remote'},
            )
            self.assertEqual(st, 200)
            self.assertEqual((r2['media_saved_count'], r2['media_total_count']), (1, 6))
            _, _, det2 = h.json_request('GET', f'{API_PREFIX}/items/{r2["favorite_id"]}', cookie=cookie)
            remotes = [m for m in det2['media'] if m['status'] == 'remote_not_fetched']
            saved_m = [m for m in det2['media'] if m['status'] == 'saved']
            self.assertEqual(len(remotes), 5)
            self.assertEqual(len(saved_m), 1)

            # Case 3: video preview_url + local image -> 1/2
            st, _, r3 = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b3-3', 'item_type': 'post', 'item_id': 'tg:b3-video-preview'},
            )
            self.assertEqual(st, 200)
            self.assertEqual((r3['media_saved_count'], r3['media_total_count']), (1, 2))
            _, _, det3 = h.json_request('GET', f'{API_PREFIX}/items/{r3["favorite_id"]}', cookie=cookie)
            self.assertEqual([m['status'] for m in det3['media']], ['remote_not_fetched', 'saved'])
            self.assertEqual(det3['media'][0]['orig_safe_url'], 'https://example.test/tg/vid-thumb.jpg')
        finally:
            h.close()

    def test_b4_no_global_lockout_clean_ip_login_session_revoke_and_ipv6_slash64(self) -> None:
        h = _FavTestHarness(
            self.tmp_dir / 'state_b4',
            rate_limit_per_ip=3,
            rate_limit_global=12,
            global_backoff_seconds=0.0,
        )
        try:
            # Pre-login owner session before attack begins
            st_init, owner_cookie, _ = h.login(extra_headers={'X-Real-IP': '198.51.100.1'})
            self.assertEqual(st_init, 200)

            # 6 attacker IPs each fail 3 times (total 18 > global threshold 12)
            for ip_idx in range(1, 7):
                atk_ip = f'203.0.113.{ip_idx}'
                for attempt in range(3):
                    st, _, err = h.json_request(
                        'POST',
                        f'{API_PREFIX}/auth/login',
                        body={'password': 'wrong-password'},
                        extra_headers={'X-Real-IP': atk_ip, 'X-Forwarded-For': f'10.0.{ip_idx}.{attempt}'},
                    )
                    self.assertEqual(st, 401)
                    self.assertEqual(err['error'], 'AUTH_FAILED')
                # 4th attempt from attacking IP MUST still be 429 even with fresh XFF
                st429, _, err429 = h.json_request(
                    'POST',
                    f'{API_PREFIX}/auth/login',
                    body={'password': TEST_PASSWORD},
                    extra_headers={'X-Real-IP': atk_ip, 'X-Forwarded-For': '10.9.9.9'},
                )
                self.assertEqual(st429, 429)
                self.assertEqual(err429['error'], 'RATE_LIMITED')

            # B4 core: Clean IP owner with correct password MUST STILL log in (200), NEVER locked out!
            st_clean, clean_cookie, _ = h.login(extra_headers={'X-Real-IP': '198.51.100.99'})
            self.assertEqual(st_clean, 200)
            self.assertTrue(clean_cookie)

            # Already logged-in owner session can STILL issue export ticket and revoke-all (200)
            st_tk, _, _ = h.json_request(
                'POST',
                f'{API_PREFIX}/export/ticket',
                cookie=owner_cookie,
                body={'password': TEST_PASSWORD},
                extra_headers={'X-Real-IP': '203.0.113.1'},  # even if sharing an attacked IP!
            )
            self.assertEqual(st_tk, 200)

            st_rev, _, rev_doc = h.json_request(
                'POST',
                f'{API_PREFIX}/auth/revoke-all',
                cookie=owner_cookie,
                body={'password': TEST_PASSWORD},
                extra_headers={'X-Real-IP': '203.0.113.1'},
            )
            self.assertEqual(st_rev, 200)
            self.assertGreaterEqual(rev_doc['revoked_count'], 2)

            # IPv6 /64 aggregation: rotating host IDs inside the same /64 triggers 429
            for host_id in (1, 2, 3):
                st, _, _ = h.json_request(
                    'POST',
                    f'{API_PREFIX}/auth/login',
                    body={'password': 'wrong-password'},
                    extra_headers={'X-Real-IP': f'2001:db8:cafe:1::{host_id}'},
                )
                self.assertEqual(st, 401)
            st_v6_block, _, _ = h.json_request(
                'POST',
                f'{API_PREFIX}/auth/login',
                body={'password': TEST_PASSWORD},
                extra_headers={'X-Real-IP': '2001:db8:cafe:1::ffff'},
            )
            self.assertEqual(st_v6_block, 429)
            # Different /64 remains unaffected
            st_v6_ok, _, _ = h.login(extra_headers={'X-Real-IP': '2001:db8:cafe:2::1'})
            self.assertEqual(st_v6_ok, 200)
        finally:
            h.close()

    def test_b5_import_and_save_strictly_enforce_db_cap_and_disk_reserve_boundaries(self) -> None:
        # Build synthetic site with 8 distinct 400 KiB valid PNG images so total > 2 MiB db_cap
        site_dir = self.tmp_dir / 'site_b5'
        shutil.copytree(FIXTURE_DIR / 'site_live', site_dir)
        rebang = site_dir / 'rebang'
        meta = json.loads((rebang / 'data' / 'meta.json').read_text(encoding='utf-8'))
        media_b5 = rebang / 'media' / 'b5'
        media_b5.mkdir(parents=True, exist_ok=True)

        items = []
        import_ids = []
        for i in range(8):
            blob = _make_valid_png_with_size(400 * 1024) + f'-unique-{i:02d}'.encode('ascii')
            (media_b5 / f'img-{i}.png').write_bytes(blob)
            item_id = f'b5-src:heavy-{i}'
            import_ids.append(item_id)
            items.append({
                'id': item_id,
                'kind': 'news',
                'channel': 'tech-ai',
                'source_id': 'b5-src',
                'source_name': 'B5 Src',
                'title': f'大图条目 {i}',
                'summary': '摘要',
                'body': '正文内容',
                'blocks': [{'type': 'p', 'text': '正文内容'}, {'type': 'img', 'src': f'media/b5/img-{i}.png'}],
                'url': f'https://example.test/b5/{i}',
                'published_at': f'2026-12-23T12:0{i}:00+08:00',
            })

        page_path = rebang / 'data' / 'channel' / 'tech-ai' / 'page-1.json'
        page = json.loads(page_path.read_text(encoding='utf-8'))
        page['items'].extend(items)
        page_path.write_text(json.dumps(page, ensure_ascii=False), encoding='utf-8')
        idx_path = rebang / 'data' / 'id-index.json'
        idx = json.loads(idx_path.read_text(encoding='utf-8'))
        for it in items:
            idx[it['id']] = 'channel/tech-ai/page-1.json'
        idx_path.write_text(json.dumps(idx, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(meta['schema'], 'rebang.site-meta/1')

        # 1. Batch import with db_cap = 1.5 MiB must stop strictly <= 1.5 MiB and keep accounting identity
        db_cap = int(1.5 * 1024 * 1024)
        h = _FavTestHarness(
            self.tmp_dir / 'state_b5_cap',
            site_root=site_dir,
            site_prev_root=None,
            db_cap_bytes=db_cap,
            import_batch_size=4,
        )
        try:
            _, cookie, _ = h.login()
            st, _, rep = h.json_request(
                'POST',
                f'{API_PREFIX}/import/commit',
                cookie=cookie,
                body={'items': import_ids},
            )
            self.assertEqual(st, 507)
            self.assertEqual(rep['error'], 'DISK_GUARD_ACTIVE')
            self.assertTrue(rep['identity_ok'])
            self.assertTrue(rep['partial_commit'])
            self.assertGreater(rep['imported_total'], 0)
            self.assertGreater(rep['deferred_disk_guard'], 0)
            self.assertEqual(rep['imported_total'] + rep['deferred_disk_guard'], len(import_ids))
            self.assertLessEqual(h.db_path.stat().st_size, db_cap)
            first_imported = rep['imported_total']
        finally:
            h.close()

        # Replay the exact same import after expanding db_cap: previously committed items skipped, rest imported!
        h_resume = _FavTestHarness(
            self.tmp_dir / 'state_b5_cap',
            site_root=site_dir,
            site_prev_root=None,
            db_cap_bytes=20 * 1024 * 1024,
            import_batch_size=4,
        )
        try:
            _, cookie2, _ = h_resume.login()
            st2, _, rep2 = h_resume.json_request(
                'POST',
                f'{API_PREFIX}/import/commit',
                cookie=cookie2,
                body={'items': import_ids},
            )
            self.assertEqual(st2, 200)
            self.assertTrue(rep2['identity_ok'])
            self.assertEqual(rep2['skipped_existing_active'], first_imported)
            self.assertEqual(rep2['imported_total'], len(import_ids) - first_imported)
            self.assertEqual(rep2['deferred_disk_guard'], 0)
        finally:
            h_resume.close()

        # 2. Boundary: db_cap = current DB size + 1 byte -> single save MUST return 507 and NOT exceed cap!
        h_one_byte = _FavTestHarness(
            self.tmp_dir / 'state_b5_1byte',
            site_root=site_dir,
            site_prev_root=None,
            db_cap_bytes=512 * 1024 * 1024,
        )
        try:
            _, cookie3, _ = h_one_byte.login()
            cur_size = h_one_byte.db_path.stat().st_size
            # Tighten db_cap to cur_size + 1 byte
            object.__setattr__(h_one_byte.app.db.config, 'db_cap_bytes', cur_size + 1)
            st_1b, _, err_1b = h_one_byte.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie3,
                body={'op_id': 'op-1byte', 'item_type': 'news', 'item_id': 'b5-src:heavy-0'},
            )
            self.assertEqual(st_1b, 507)
            self.assertEqual(err_1b['error'], 'DISK_GUARD_ACTIVE')
            self.assertLessEqual(h_one_byte.db_path.stat().st_size, cur_size + 1)
        finally:
            h_one_byte.close()

        # 3. Boundary: available disk space right on static_reserve_bytes line -> save returns 507
        reserve = int(2.5 * 1024 * 1024 * 1024)
        h_exact_res = _FavTestHarness(
            self.tmp_dir / 'state_b5_res',
            site_root=site_dir,
            site_prev_root=None,
            static_reserve_bytes=reserve,
            free_bytes_fn=lambda _p: reserve,  # exact reserve line: 0 headroom
        )
        try:
            _, cookie4, _ = h_exact_res.login()
            st_r, _, err_r = h_exact_res.json_request(
                'POST',
                f'{API_PREFIX}/ops/save',
                cookie=cookie4,
                body={'op_id': 'op-res-line', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st_r, 507)
            self.assertEqual(err_r['reason'], 'insufficient_disk_reserve')

            # Also check op_id conflict on different item & lone surrogate sanitization in import
            object.__setattr__(h_exact_res.app.db.config, 'static_reserve_bytes', 0)
            st_ok, _, _ = h_exact_res.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie4,
                body={'op_id': 'op-reuse-target', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st_ok, 200)
            st_conf, _, conf = h_exact_res.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie4,
                body={'op_id': 'op-reuse-target', 'item_type': 'news', 'item_id': 'github-blog:s1-merged-folded'},
            )
            self.assertEqual(st_conf, 409)
            self.assertEqual(conf['error'], 'OP_ID_CONFLICT')

            # Lone surrogate in import title does not crash with 500
            st_surr, _, rep_surr = h_exact_res.json_request(
                'POST',
                f'{API_PREFIX}/import/commit',
                cookie=cookie4,
                raw_body=b'{"items":[{"id":"surr:1","title":"bad \\ud83d title"}]}',
            )
            self.assertEqual(st_surr, 200)
            self.assertTrue(rep_surr['identity_ok'])
            self.assertEqual(rep_surr['imported_legacy_card'], 1)
        finally:
            h_exact_res.close()

    def test_b6_disk_guard_blocks_growth_only_allows_login_logout_revoke_trash_read_export(self) -> None:
        # Seed a body_pending item from site_prev (ieee-spectrum:s3-body-refilled) that becomes full_body in site_live
        b6_live = self.tmp_dir / 'b6_live'
        shutil.copytree(FIXTURE_DIR / 'site_prev', b6_live)
        avail = [10 * 1024 * 1024 * 1024]
        h = _FavTestHarness(
            self.tmp_dir / 'state_b6',
            site_root=b6_live,
            site_prev_root=None,
            static_reserve_bytes=int(2.5 * 1024**3),
            free_bytes_fn=lambda _p: avail[0],
        )
        try:
            # Seed one normal item and one body_pending item while healthy
            _, cookie0, _ = h.login()
            st, _, pend = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie0,
                body={'op_id': 'op-b6-pend', 'item_type': 'news', 'item_id': 'ieee-spectrum:s3-body-refilled'},
            )
            self.assertEqual(st, 200)
            self.assertEqual(pend['completeness'], 'body_pending')
            # Swap live tree to site_live (now translated + has S1)
            shutil.rmtree(b6_live)
            shutil.copytree(FIXTURE_DIR / 'site_live', b6_live)
            st, _, s1 = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie0,
                body={'op_id': 'op-b6-s1', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 200)

            # Now breach BOTH disk reserve (< 2.5 GiB) AND db_cap!
            avail[0] = 512 * 1024 * 1024
            object.__setattr__(h.app.db.config, 'db_cap_bytes', 1024)

            # 1. Owner MUST still be able to log in freshly!
            st_login, cookie, _ = h.login(device_label='emergency-recovery')
            self.assertEqual(st_login, 200)

            # 2. Reads MUST succeed
            st_st, _, state_doc = h.json_request('GET', f'{API_PREFIX}/state', cookie=cookie)
            self.assertEqual(st_st, 200)
            self.assertEqual(len(state_doc['items']), 2)
            st_det, _, _ = h.json_request('GET', f'{API_PREFIX}/items/{s1["favorite_id"]}', cookie=cookie)
            self.assertEqual(st_det, 200)

            # 3. Trash & Restore MUST succeed
            st_tr, _, tr = h.json_request(
                'POST', f'{API_PREFIX}/ops/trash', cookie=cookie,
                body={'op_id': 'op-b6-trash', 'favorite_id': s1['favorite_id'], 'expected_rev': 1},
            )
            self.assertEqual(st_tr, 200)
            self.assertEqual(tr['state'], 'trashed')
            st_rs, _, rs = h.json_request(
                'POST', f'{API_PREFIX}/ops/restore', cookie=cookie,
                body={'op_id': 'op-b6-restore', 'favorite_id': s1['favorite_id'], 'expected_rev': 2},
            )
            self.assertEqual(st_rs, 200)
            self.assertEqual(rs['state'], 'active')

            # 4. Export ticket & ZIP download MUST succeed
            st_tk, _, tk = h.json_request(
                'POST', f'{API_PREFIX}/export/ticket', cookie=cookie, body={'password': TEST_PASSWORD}
            )
            self.assertEqual(st_tk, 200)
            st_dl, _, zbytes = h.request('GET', tk['download_url'], cookie=cookie)
            self.assertEqual(st_dl, 200)
            with zipfile.ZipFile(io.BytesIO(zbytes), 'r') as zf:
                self.assertIsNone(zf.testzip())

            # 5. Growth writes (new save, import, refill) MUST return 507 DISK_GUARD_ACTIVE
            st_new, _, e1 = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b6-grow', 'item_type': 'news', 'item_id': 'github-blog:s1-merged-folded'},
            )
            self.assertEqual(st_new, 507)
            self.assertEqual(e1['error'], 'DISK_GUARD_ACTIVE')

            st_imp, _, e2 = h.json_request(
                'POST', f'{API_PREFIX}/import/commit', cookie=cookie,
                body={'items': ['github-blog:s1-merged-folded']},
            )
            self.assertEqual(st_imp, 507)
            self.assertEqual(e2['error'], 'DISK_GUARD_ACTIVE')

            st_refill, _, e3 = h.json_request(
                'POST', f'{API_PREFIX}/ops/refill', cookie=cookie,
                body={'op_id': 'op-b6-refill', 'favorite_id': pend['favorite_id'], 'expected_rev': pend['rev']},
            )
            self.assertEqual(st_refill, 507)
            self.assertEqual(e3['error'], 'DISK_GUARD_ACTIVE')

            # Idempotent re-save of already-active item returns 200 without growing DB
            st_idem, _, idem = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b6-idem', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st_idem, 200)
            self.assertTrue(idem['already_saved'])

            # 6. Logout & revoke-all MUST succeed
            st_lo, _, _ = h.json_request('POST', f'{API_PREFIX}/auth/logout', cookie=cookie, body={})
            self.assertEqual(st_lo, 200)
            st_rv, _, _ = h.json_request(
                'POST', f'{API_PREFIX}/auth/revoke-all', cookie=cookie0, body={'password': TEST_PASSWORD}
            )
            self.assertEqual(st_rv, 200)
        finally:
            h.close()

    def test_b7_streaming_zip_low_memory_mid_error_corrupt_and_nonblocking_writes(self) -> None:
        import subprocess
        import sys

        from rebang.fav_server import export_zip

        # 1. Subprocess memory ceiling test: 600 x 150 KB (~90 MiB DB; scales O(1) to 2000 x 100 KB)
        script = """
import json, sqlite3, tempfile, tracemalloc
from pathlib import Path
from rebang.fav_server.config import FavConfig
from rebang.fav_server.db import FavDatabase
from rebang.fav_server.export_zip import stream_export_zip

class NullSink:
    def __init__(self): self.total = 0
    def write(self, b): self.total += len(b); return len(b)
    def flush(self): pass

with tempfile.TemporaryDirectory() as d:
    p = Path(d) / 'big.sqlite3'
    cfg = FavConfig(db_path=p, auth_path=Path(d) / 'o.json', site_root=Path(d), enforce_permissions=False)
    db = FavDatabase(cfg)
    db.init_db()
    body_100k = '甲乙丙丁' * 12500  # ~150 KB UTF-8 bytes
    payload_str = json.dumps({'schema': 'rebang.fav-snapshot/1', 'title': 'T', 'summary': 'S', 'body': body_100k, 'blocks': []}, ensure_ascii=False)
    with db.write_transaction(check_disk_guard=False) as conn:
        for i in range(600):
            fid = f'fav_{i:024x}'
            sid = f'snap_{i:024x}'
            conn.execute(
                "INSERT INTO favorites VALUES (?, 'news', ?, '', 'active', 1, '2026-12-23T00:00:00Z', 'exact', '2026-12-23T00:00:00Z', NULL, NULL)",
                (fid, f'src:{i}'),
            )
            conn.execute(
                "INSERT INTO snapshots VALUES (?, ?, 1, 1, 'site_live', 'full_body', 'not_applicable', 0, 0, NULL, NULL, '2026-12-23T00:00:00Z', 'Title', 'src', 'Src', '', '', '', '', '', ?)",
                (sid, fid, payload_str),
            )
    del body_100k, payload_str
    tracemalloc.start()
    sink = NullSink()
    written = stream_export_zip(db, sink, now_ts=1798000000.0)
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(json.dumps({'written': written, 'peak_bytes': peak, 'db_bytes': p.stat().st_size}))
"""
        proc = subprocess.run(
            [sys.executable, '-c', script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        metrics = json.loads(proc.stdout.strip())
        # Peak Python heap during export of ~90 MiB DB must stay well under 32 MiB (O(1) streaming!)
        self.assertGreater(metrics['db_bytes'], 40 * 1024 * 1024)
        self.assertLess(metrics['peak_bytes'], 32 * 1024 * 1024, f'streaming export peak too high: {metrics}')

        # 2. Mid-stream exception MUST NOT emit a valid truncated ZIP archive
        h = _FavTestHarness(self.tmp_dir / 'state_b7')
        try:
            _, cookie, _ = h.login()
            st, _, _ = h.json_request(
                'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                body={'op_id': 'op-b7-1', 'item_type': 'news', 'item_id': 'mit-news-ai:s1-translated-long'},
            )
            self.assertEqual(st, 200)

            orig_render = export_zip.render_favorite_markdown

            def exploding_render(_item, _media):
                raise RuntimeError('simulated mid-export OOM')

            export_zip.render_favorite_markdown = exploding_render
            buf = io.BytesIO()
            try:
                with self.assertRaises(RuntimeError):
                    export_zip.stream_export_zip(h.app.db, buf, now_ts=h.clock())
            finally:
                export_zip.render_favorite_markdown = orig_render

            with self.assertRaises(zipfile.BadZipFile), zipfile.ZipFile(io.BytesIO(buf.getvalue()), 'r') as zf:
                zf.testzip()

            # 3. Slow client download must NOT block concurrent POST /ops/save, and 2nd export gets 429
            entered = threading.Event()
            release = threading.Event()
            orig_stream = export_zip.stream_export_zip

            def slow_stream(db, target, *, now_ts):
                entered.set()
                release.wait(timeout=5.0)
                return orig_stream(db, target, now_ts=now_ts)

            from rebang.fav_server import http_app
            http_app.stream_export_zip = slow_stream  # type: ignore[attr-defined]
            try:
                _, _, tk1 = h.json_request(
                    'POST', f'{API_PREFIX}/export/ticket', cookie=cookie, body={'password': TEST_PASSWORD}
                )
                _, _, tk2 = h.json_request(
                    'POST', f'{API_PREFIX}/export/ticket', cookie=cookie, body={'password': TEST_PASSWORD}
                )
                dl_result: list[int] = []

                def run_dl() -> None:
                    code, _, _ = h.request('GET', tk1['download_url'], cookie=cookie)
                    dl_result.append(code)

                t = threading.Thread(target=run_dl)
                t.start()
                self.assertTrue(entered.wait(timeout=5.0))

                # Concurrent second export gets 429 EXPORT_IN_PROGRESS
                st_busy, _, busy_doc = h.json_request('GET', tk2['download_url'], cookie=cookie)
                self.assertEqual(st_busy, 429)
                self.assertEqual(busy_doc['error'], 'EXPORT_IN_PROGRESS')

                # Concurrent POST /ops/save succeeds immediately while export is paused!
                st_save, _, _ = h.json_request(
                    'POST', f'{API_PREFIX}/ops/save', cookie=cookie,
                    body={'op_id': 'op-b7-concurrent', 'item_type': 'news', 'item_id': 'github-blog:s1-merged-folded'},
                )
                self.assertEqual(st_save, 200)

                release.set()
                t.join(timeout=5.0)
                self.assertEqual(dl_result, [200])
            finally:
                http_app.stream_export_zip = orig_stream  # type: ignore[attr-defined]
        finally:
            h.close()

    def test_b8_markdown_export_escapes_all_injection_vectors(self) -> None:
        import re

        from rebang.fav_server.export_zip import render_favorite_markdown

        hostile_item = {
            'favorite_id': 'fav_000000000000000000000099',
            'item_id': 'evil:md-inject',
            'item_type': 'news',
            'state': 'active',
            'completeness': 'full_body',
            'capture_source': 'site_live',
            'orig_status': 'saved',
            'source_name': '[src](javascript:alert(0))',
            'canonical_url': 'https://example.test/path_(a)_[b]',
            'title': '标题\n![t](https://evil.test/pixel?x=1) # Fake',
            'payload': {
                'summary': '摘要 [点我](javascript:alert(1)) <https://evil.test/auto>',
                'blocks': [
                    {'type': 'p', 'text': '正文 ![img](https://evil.test/p.png) [x](javascript:alert(2))'},
                    {'type': 'h', 'text': '子标题\n[h](javascript:alert(3))'},
                    {'type': 'quote', 'text': '引用 ![q](https://evil.test/q.png)'},
                    {'type': 'ul', 'items': ['列表 [li](javascript:alert(4))\n![li](https://evil.test/li.png)']},
                    {'type': 'ol', 'items': ['序号 [ol](javascript:alert(5))']},
                    {'type': 'pre', 'text': '```\n[breakout](javascript:alert(6))\n```'},
                    {'type': 'img', 'media_ord': 0, 'alt': '图注](https://evil.test/alt.png)![x'},
                ],
                'quote': {'text': '外层引用 [qt](javascript:alert(7))'},
                'orig': {
                    'title': 'Orig ![ot](https://evil.test/ot.png)',
                    'summary': 'OrigSum [os](javascript:alert(8))',
                    'body': 'OrigBody ![ob](https://evil.test/ob.png) [ob2](javascript:alert(9))',
                    'texts': ['OrigText [tx](javascript:alert(10))'],
                },
            },
        }
        media_entries = [
            {
                'ord': 0,
                'role': 'block',
                'export_path': 'media/abc123.png',
                'caption': 'cap](https://evil.test/c.png)',
                'orig_safe_url': '',
                'status': 'saved',
            },
            {
                'ord': 1,
                'role': 'blogger_media',
                'export_path': '',
                'caption': 'remote![r](https://evil.test/r.png)',
                'orig_safe_url': 'https://example.test/ok_(1).jpg',
                'status': 'remote_not_fetched',
            },
        ]
        md = render_favorite_markdown(hostile_item, media_entries)

        # Title must be strictly single-line (first line starts with '# ', second line is blank)
        md_lines = md.splitlines()
        self.assertTrue(md_lines[0].startswith('# '))
        self.assertEqual(md_lines[1], '')

        # Strip fenced code blocks (4+ backticks) before checking active Markdown links/images
        md_no_code = re.sub(r'````text\n.*?\n````', '', md, flags=re.DOTALL)

        # ZERO unescaped Markdown image syntax pointing outside ../media/
        unescaped_imgs = re.findall(r'(?<!\\)!\[(?:\\.|[^\]\\])*\]\(([^)]+)\)', md_no_code)
        self.assertEqual(unescaped_imgs, ['../media/abc123.png'])

        # ZERO unescaped Markdown inline links [text](url)
        unescaped_links = re.findall(r'(?<![\\!])\[(?:\\.|[^\]\\])*\]\(([^)]+)\)', md_no_code)
        self.assertEqual(unescaped_links, [])

        # ZERO javascript: or evil.test autolinks <...>
        autolinks = re.findall(r'<([^>\s]+)>', md_no_code)
        self.assertEqual(
            autolinks,
            ['https://example.test/path_%28a%29_%5Bb%5D', 'https://example.test/ok_%281%29.jpg'],
        )
        # Ensure URL with '>' is rejected by sanitize_http_url as well
        self.assertEqual(sanitize_http_url('https://a.test/>[z](javascript:alert(2))'), '')

    def test_b9_all_methods_and_error_responses_include_security_headers_and_json(self) -> None:
        h = _FavTestHarness(self.tmp_dir / 'state_b9')
        try:
            # Standard unsupported/disallowed methods: HEAD, OPTIONS, TRACE, FOOBAR
            for method, expected_code in (('HEAD', 405), ('OPTIONS', 405), ('TRACE', 405), ('FOOBAR', 501)):
                with self.subTest(method=method):
                    st, hdrs, body = h.request(method, f'{API_PREFIX}/state')
                    self.assertEqual(st, expected_code)
                    _assert_security_headers(self, hdrs)
                    self.assertTrue(hdrs.get('content-type', '').startswith('application/json'))
                    if method == 'HEAD':
                        self.assertEqual(body, b'')
                    else:
                        doc = json.loads(body.decode('utf-8'))
                        self.assertIn('error', doc)

            # Raw malformed request line (400) and oversized URI (414) must ALSO carry all 5 security headers + JSON
            for label, raw_req, expected_status in (
                ('malformed_400', b'NOT_A_VALID_HTTP_LINE\r\n\r\n', 400),
                ('oversized_414', b'GET /' + (b'a' * 70000) + b' HTTP/1.0\r\n\r\n', 414),
            ):
                with self.subTest(label=label):
                    sock = socket.create_connection(('127.0.0.1', h.port), timeout=5.0)
                    try:
                        sock.sendall(raw_req)
                        chunks = []
                        while True:
                            chunk = sock.recv(4096)
                            if not chunk:
                                break
                            chunks.append(chunk)
                        raw_resp = b''.join(chunks)
                    finally:
                        sock.close()
                    head_raw, _, body_raw = raw_resp.partition(b'\r\n\r\n')
                    head_lines = head_raw.decode('iso-8859-1').split('\r\n')
                    self.assertIn(f' {expected_status} ', head_lines[0])
                    hdr_map = {}
                    for line in head_lines[1:]:
                        k, _, v = line.partition(':')
                        hdr_map[k.strip().lower()] = v.strip()
                    _assert_security_headers(self, hdr_map)
                    self.assertTrue(hdr_map.get('content-type', '').startswith('application/json'))
                    doc = json.loads(body_raw.decode('utf-8'))
                    self.assertEqual(doc['error'], f'HTTP_{expected_status}')
        finally:
            h.close()

    def test_b5_short_cards_and_pure_ids_near_db_cap_and_disk_reserve_same_op_id_replay(self) -> None:
        # Also verify bumped backlog queue size (R2 non-blocking suggestion)
        self.assertGreaterEqual(ThreadingFavTCPServer.request_queue_size, 32)
        self.assertGreaterEqual(ThreadingFavUnixServer.request_queue_size, 32)

        # 1. 200 short cards with db_cap headroom of 20 / 100 / 200 KiB + same op_id replay after raising cap
        short_cards = [
            {'id': f'b5-short:{i}', 'title': f'短卡 {i}', 'summary': '短摘要内容' * 12}
            for i in range(200)
        ]
        for headroom_kib in (20, 100, 200):
            with self.subTest(headroom_kib=headroom_kib):
                state_dir = self.tmp_dir / f'b5_short_{headroom_kib}'
                h = _FavTestHarness(state_dir, static_reserve_bytes=0, db_cap_bytes=512 * 1024 * 1024)
                try:
                    _, cookie, _ = h.login()
                    base_sz = h.db_path.stat().st_size
                    cap = base_sz + headroom_kib * 1024
                    object.__setattr__(h.app.db.config, 'db_cap_bytes', cap)
                    op_id = f'op-b5-short-{headroom_kib}'

                    st, _, rep = h.json_request(
                        'POST',
                        f'{API_PREFIX}/import/commit',
                        cookie=cookie,
                        body={'op_id': op_id, 'items': short_cards},
                    )
                    self.assertTrue(rep['identity_ok'], f'identity_ok must always be True: {rep}')
                    self.assertLessEqual(h.db_path.stat().st_size, cap)
                    if st == 200:
                        self.assertEqual(rep['imported_total'], 200)
                        self.assertEqual(rep['deferred_disk_guard'], 0)
                    else:
                        self.assertEqual(st, 507)
                        self.assertEqual(rep['error'], 'DISK_GUARD_ACTIVE')
                        self.assertGreater(rep['deferred_disk_guard'], 0)
                        self.assertEqual(rep['imported_total'] + rep['deferred_disk_guard'], 200)
                        first_imported = rep['imported_total']
                        first_deferred = rep['deferred_disk_guard']

                        # Raise cap and replay with the EXACT SAME op_id -> must resume & finish all 200!
                        object.__setattr__(h.app.db.config, 'db_cap_bytes', 512 * 1024 * 1024)
                        st2, _, rep2 = h.json_request(
                            'POST',
                            f'{API_PREFIX}/import/commit',
                            cookie=cookie,
                            body={'op_id': op_id, 'items': short_cards},
                        )
                        self.assertEqual(st2, 200)
                        self.assertTrue(rep2['identity_ok'])
                        self.assertEqual(rep2['skipped_existing_active'], first_imported)
                        self.assertEqual(rep2['imported_total'], first_deferred)
                        self.assertEqual(rep2['deferred_disk_guard'], 0)

                    with h.app.db.read_connection() as conn:
                        total_rows = conn.execute('SELECT COUNT(*) FROM favorites').fetchone()[0]
                    self.assertEqual(total_rows, 200)
                finally:
                    h.close()

        # 2. Pure IDs near db_cap + same op_id replay
        pure_ids = [f'b5-pure:{i}' for i in range(400)]
        h_pure = _FavTestHarness(self.tmp_dir / 'b5_pure', static_reserve_bytes=0, db_cap_bytes=512 * 1024 * 1024)
        try:
            _, cookie, _ = h_pure.login()
            cap = h_pure.db_path.stat().st_size + 100 * 1024
            object.__setattr__(h_pure.app.db.config, 'db_cap_bytes', cap)
            st, _, rep = h_pure.json_request(
                'POST', f'{API_PREFIX}/import/commit', cookie=cookie,
                body={'op_id': 'op-b5-pure', 'items': pure_ids},
            )
            self.assertEqual(st, 507)
            self.assertTrue(rep['identity_ok'])
            self.assertGreater(rep['imported_total'], 0)
            self.assertGreater(rep['deferred_disk_guard'], 0)
            self.assertEqual(rep['imported_total'] + rep['deferred_disk_guard'], 400)
            self.assertLessEqual(h_pure.db_path.stat().st_size, cap)

            object.__setattr__(h_pure.app.db.config, 'db_cap_bytes', 512 * 1024 * 1024)
            st2, _, rep2 = h_pure.json_request(
                'POST', f'{API_PREFIX}/import/commit', cookie=cookie,
                body={'op_id': 'op-b5-pure', 'items': pure_ids},
            )
            self.assertEqual(st2, 200)
            self.assertTrue(rep2['identity_ok'])
            self.assertEqual(rep2['skipped_existing_active'] + rep2['imported_total'], 400)
            self.assertEqual(rep2['deferred_disk_guard'], 0)
        finally:
            h_pure.close()

        # 3. Default 512 MiB db_cap, dynamic free disk space = 2.5 GiB + 200 KiB minus DB growth (R2 reserve.py)
        reserve = int(2.5 * 1024 * 1024 * 1024)
        free_extra = [200 * 1024]
        db_box: dict[str, object] = {}

        def dynamic_free(_folder: Path) -> int:
            p = db_box.get('path')
            if isinstance(p, Path) and p.exists():
                grown = max(0, p.stat().st_size - int(db_box['base']))
                return reserve + free_extra[0] - grown
            return reserve + free_extra[0]

        h_res = _FavTestHarness(
            self.tmp_dir / 'b5_reserve_200k',
            static_reserve_bytes=reserve,
            db_cap_bytes=512 * 1024 * 1024,
            free_bytes_fn=dynamic_free,
        )
        try:
            db_box['path'] = h_res.db_path
            db_box['base'] = h_res.db_path.stat().st_size
            _, cookie, _ = h_res.login()
            cards_400 = [{'id': f'b5-res:{i}', 'title': 't', 'summary': 's' * 200} for i in range(400)]
            st, _, rep = h_res.json_request(
                'POST', f'{API_PREFIX}/import/commit', cookie=cookie,
                body={'op_id': 'op-b5-res-400', 'items': cards_400},
            )
            self.assertEqual(st, 507)
            self.assertEqual(rep['error'], 'DISK_GUARD_ACTIVE')
            self.assertEqual(rep['reason'], 'insufficient_disk_reserve')
            self.assertTrue(rep['identity_ok'])
            self.assertGreater(rep['imported_total'], 0)
            self.assertGreater(rep['deferred_disk_guard'], 0)
            self.assertEqual(rep['imported_total'] + rep['deferred_disk_guard'], 400)
            self.assertGreaterEqual(dynamic_free(h_res.db_path.parent), reserve)

            # Free space and replay with the EXACT SAME op_id -> finishes all 400 cleanly!
            free_extra[0] = 50 * 1024 * 1024
            st2, _, rep2 = h_res.json_request(
                'POST', f'{API_PREFIX}/import/commit', cookie=cookie,
                body={'op_id': 'op-b5-res-400', 'items': cards_400},
            )
            self.assertEqual(st2, 200)
            self.assertTrue(rep2['identity_ok'])
            self.assertEqual(rep2['skipped_existing_active'], rep['imported_total'])
            self.assertEqual(rep2['imported_total'], rep['deferred_disk_guard'])
            self.assertEqual(rep2['deferred_disk_guard'], 0)
        finally:
            h_res.close()


if __name__ == '__main__':
    unittest.main()
