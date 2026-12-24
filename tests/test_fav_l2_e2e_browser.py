"""L2 端到端真浏览器联调测试（真实 rebang.fav_server + 本地同源反代 + fav_synthetic 夹具，item:925）。

覆盖：
1. 匿名访客刷频道/博主/热搜/文章正文 -> 0 次 /api/fav/* 请求（M11）
2. 未部署 404 HTML 静默回退本机收藏，PR #266 零退化
3. 登录 → 5 处收藏入口点星保存 S1 带图双语长文 / S2 X 0 本站图 / S3 body_pending / S4 预览 / S5 往日热搜
4. 清空 localStorage + 移除站内条目后跨设备重读快照、切换中文/原文、读取 /api/fav/v1/media/<sha256>、外链图 0 外发请求
5. S3 译完后点「补存全文」升级为 full_body
6. 回收站撤销恢复（无一键清空全部）+ 旧本机收藏导入恒等式对账（原样保留 localStorage 不动）
7. 二次验密浏览器原生流式下载 ZIP（含 manifest.json / favorites.json / markdown/ / media/）
8. 后端停服 502 显示「暂时没连上 · 重试」非空态
9. 4 视口（1440x900 / 768x1024 / 844x390 / 390x844）× 深浅双色零溢出零报错
"""
from __future__ import annotations

import http.client
import io
import json
import mimetypes
import os
import shutil
import socketserver
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from rebang.fav_server.auth import write_owner_file
from rebang.fav_server.config import FavConfig
from rebang.fav_server.http_app import FavApplication, make_tcp_server

ROOT = Path(__file__).resolve().parents[1]
WEB_SRC = ROOT / 'web-v11'
SYNTH_FIX = ROOT / 'tests' / 'fixtures' / 'rebang' / 'fav_synthetic'

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class _ThreadingProxyServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _prepare_static_site(dst_rebang: Path) -> None:
    """Copy web-v11 assets into dst_rebang and inject <!--FEATURES--> tags like rebang.site.builder."""
    for item in WEB_SRC.iterdir():
        target = dst_rebang / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        elif item.is_file():
            shutil.copy2(item, target)
    index_path = dst_rebang / 'index.html'
    html = index_path.read_text(encoding='utf-8')
    features = sorted(p for p in (dst_rebang / 'features').glob('*.js') if p.is_file())
    tags = '\n'.join(f'<script src="{p.relative_to(dst_rebang).as_posix()}"></script>' for p in features)
    index_path.write_text(html.replace('<!--FEATURES-->', tags), encoding='utf-8')

    # Synthesize minimal bloggers.json & blogger/all/all/page-1.json so Blogger view renders S2/S4/S6/S7 cleanly
    data_dir = dst_rebang / 'data'
    meta = json.loads((data_dir / 'meta.json').read_text(encoding='utf-8'))
    built_at = meta['built_at']
    blogger_rev = meta['blogger_revision']

    all_posts = []
    platforms = []
    for plat_id, plat_name in (('x', '推特'), ('blog', '博客'), ('youtube', '油管'), ('weibo', '微博')):
        page_path = data_dir / 'blogger' / plat_id / 'all' / 'page-1.json'
        if not page_path.is_file():
            continue
        doc = json.loads(page_path.read_text(encoding='utf-8'))
        plat_items = doc.get('items') or []
        for idx, it in enumerate(plat_items):
            if not isinstance(it.get('feed_order'), int):
                it['feed_order'] = idx
        page_path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
        all_posts.extend(plat_items)
        accounts = []
        for it in plat_items:
            b = it.get('blogger') or {}
            accounts.append({
                'key': b.get('handle') or it['source_id'],
                'handle': b.get('handle') or it['source_id'],
                'display_name': b.get('display_name') or it.get('source_name') or '',
                'count': 1,
                'pages': 1,
            })
        platforms.append({
            'id': plat_id,
            'name': plat_name,
            'count': len(plat_items),
            'pages': 1,
            'accounts': accounts,
        })

    bloggers_doc = {
        'schema': 'rebang.bloggers/1',
        'built_at': built_at,
        'blogger_revision': blogger_rev,
        'total': len(all_posts),
        'pages': 1,
        'items': [],
        'platforms': platforms,
    }
    (data_dir / 'bloggers.json').write_text(json.dumps(bloggers_doc, ensure_ascii=False), encoding='utf-8')
    all_dir = data_dir / 'blogger' / 'all' / 'all'
    all_dir.mkdir(parents=True, exist_ok=True)
    (all_dir / 'page-1.json').write_text(json.dumps({
        'schema': 'rebang.page/1',
        'platform': 'all',
        'key': 'all',
        'built_at': built_at,
        'blogger_revision': blogger_rev,
        'page': 1,
        'pages': 1,
        'total': len(all_posts),
        'has_more': False,
        'items': all_posts,
    }, ensure_ascii=False), encoding='utf-8')


def _make_proxy_handler(
    *,
    static_root: Path,
    api_host: str,
    api_port: int,
    state_box: dict[str, object],
):
    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt: str, *args: object) -> None:
            del fmt, args

        def _handle(self) -> None:
            parsed = urlsplit(self.path)
            path = unquote(parsed.path)
            if path.startswith('/api/fav/'):
                api_log = state_box['api_requests']
                assert isinstance(api_log, list)
                api_log.append((self.command, self.path))
                mode = state_box['api_mode']
                if mode == 'undeployed_404':
                    body = b'<!doctype html><html><body><h1>404 Not Found</h1></body></html>'
                    self.send_response(404)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    if self.command != 'HEAD':
                        self.wfile.write(body)
                    return
                if mode == 'down_502':
                    body = b'<html><body>502 Bad Gateway</body></html>'
                    self.send_response(502)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    if self.command != 'HEAD':
                        self.wfile.write(body)
                    return
                if mode == 'rate_limit_429_html':
                    body = b'<!doctype html><html><body><h1>429 Too Many Requests</h1></body></html>'
                    self.send_response(429)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    if self.command != 'HEAD':
                        self.wfile.write(body)
                    return
                if mode == 'rate_limit_429_json':
                    body = b'{"error":"RATE_LIMITED","message":"too many requests"}'
                    self.send_response(429)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    if self.command != 'HEAD':
                        self.wfile.write(body)
                    return
                delay_map = state_box.get('delays')
                if isinstance(delay_map, dict):
                    for prefix, secs in delay_map.items():
                        if path.startswith(prefix) and secs > 0:
                            time.sleep(secs)
                            break
                # Forward to real L1 rebang.fav_server TCP instance
                content_len = int(self.headers.get('Content-Length') or '0')
                req_body = self.rfile.read(content_len) if content_len > 0 else None
                fwd_headers: dict[str, str] = {}
                for k in ('Cookie', 'Origin', 'Content-Type', 'Accept'):
                    v = self.headers.get(k)
                    if v is not None:
                        fwd_headers[k] = v
                if req_body is not None:
                    fwd_headers['Content-Length'] = str(len(req_body))
                fwd_headers['X-Real-IP'] = '127.0.0.1'
                conn = http.client.HTTPConnection(api_host, api_port, timeout=15)
                try:
                    conn.request(self.command, self.path, body=req_body, headers=fwd_headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                    self.send_response(resp.status)
                    for hk, hv in resp.getheaders():
                        low = hk.lower()
                        if low in ('transfer-encoding', 'connection', 'content-length'):
                            continue
                        self.send_header(hk, hv)
                    self.send_header('Content-Length', str(len(raw)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    if self.command != 'HEAD':
                        self.wfile.write(raw)
                finally:
                    conn.close()
                return

            rel = path.lstrip('/') or 'index.html'
            target = (static_root / rel).resolve()
            try:
                target.relative_to(static_root.resolve())
            except ValueError:
                self.send_response(403)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if not target.is_file():
                self.send_response(404)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.send_header('Content-Length', '9')
                self.send_header('Connection', 'close')
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(b'not found')
                return
            data = target.read_bytes()
            mime, _ = mimetypes.guess_type(target.name)
            self.send_response(200)
            self.send_header('Content-Type', mime or 'application/octet-stream')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Connection', 'close')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def do_GET(self) -> None:
            self._handle()

        def do_POST(self) -> None:
            self._handle()

        def do_HEAD(self) -> None:
            self._handle()

    return ProxyHandler


@unittest.skipUnless(sync_playwright, 'optional Playwright is unavailable')
class FavL2EndToEndBrowserTests(unittest.TestCase):
    PASSWORD = 'correct-horse-battery-staple-925'

    @classmethod
    def setUpClass(cls) -> None:
        cls.playwright = sync_playwright().start()
        executable = os.getenv('NEWS_TEST_CHROME') or next(
            (path for path in ('/opt/ungoogled-chromium/chrome', '/usr/bin/google-chrome') if Path(path).is_file()),
            None,
        )
        try:
            cls.browser = cls.playwright.chromium.launch(
                executable_path=executable,
                headless=True,
                args=['--no-sandbox', '--disable-crash-reporter', '--disable-breakpad'],
            )
        except Exception as exc:
            cls.playwright.stop()
            raise unittest.SkipTest(f'Browser unavailable: {str(exc).splitlines()[0]}')

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()

    def _start_stack(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        site_live = root / 'site_live'
        site_prev = root / 'site_prev'
        shutil.copytree(SYNTH_FIX / 'site_live', site_live)
        shutil.copytree(SYNTH_FIX / 'site_prev', site_prev)
        _prepare_static_site(site_live / 'rebang')

        db_path = root / 'db' / 'favorites.sqlite3'
        auth_path = root / 'auth' / 'owner.json'
        write_owner_file(auth_path, self.PASSWORD, iterations=10_000)

        # Pre-allocate proxy port by binding first with placeholder, then start L1 backend with exact allowed origin
        state_box: dict[str, object] = {'api_mode': 'live', 'api_requests': []}
        # Start L1 first, then proxy; update allowed_origins by constructing FavConfig after knowing proxy port
        dummy_proxy = _ThreadingProxyServer(('127.0.0.1', 0), BaseHTTPRequestHandler)
        proxy_port = dummy_proxy.server_address[1]
        dummy_proxy.server_close()

        origin = f'http://127.0.0.1:{proxy_port}'
        config = FavConfig(
            db_path=db_path,
            auth_path=auth_path,
            site_root=site_live,
            site_prev_root=site_prev,
            allowed_origins=(origin,),
            cookie_name='sg_fav_test',
            cookie_secure=False,
            pbkdf2_iterations=10_000,
            enforce_permissions=False,
            free_bytes_fn=lambda _p: 20 * 1024 * 1024 * 1024,
        )
        app = FavApplication(config, log_stream=io.StringIO())
        app.startup_check()
        # Seed a realistic DO local encrypted backup timestamp in schema_meta
        with app.db.write_transaction(check_disk_guard=False) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('last_local_backup_at', ?)",
                ('2026-12-23T14:00:00+08:00',),
            )

        api_server = make_tcp_server(app, host='127.0.0.1', port=0)
        api_port = api_server.server_address[1]
        api_thread = threading.Thread(target=api_server.serve_forever, daemon=True)
        api_thread.start()
        self.addCleanup(api_server.server_close)
        self.addCleanup(api_server.shutdown)

        proxy_handler = _make_proxy_handler(
            static_root=site_live / 'rebang',
            api_host='127.0.0.1',
            api_port=api_port,
            state_box=state_box,
        )
        proxy_server = _ThreadingProxyServer(('127.0.0.1', proxy_port), proxy_handler)
        proxy_thread = threading.Thread(target=proxy_server.serve_forever, daemon=True)
        proxy_thread.start()
        self.addCleanup(proxy_server.server_close)
        self.addCleanup(proxy_server.shutdown)

        return {
            'root': root,
            'site_live': site_live,
            'site_prev': site_prev,
            'origin': origin,
            'app': app,
            'state_box': state_box,
        }

    def _new_page(self, *, viewport: dict[str, int], origin: str):
        context = self.browser.new_context(viewport=viewport, locale='zh-CN', accept_downloads=True)
        self.addCleanup(context.close)
        page = context.new_page()
        page_errors: list[str] = []
        external_requests: list[str] = []
        page.on('pageerror', lambda err: page_errors.append(str(err)))

        def guard_external(route):
            url = route.request.url
            if url.startswith(origin + '/') or url == origin:
                route.continue_()
                return
            external_requests.append(url)
            route.abort('blockedbyclient')

        page.route('**/*', guard_external)
        return context, page, page_errors, external_requests

    def test_m11_anonymous_zero_requests_and_undeployed_404_zero_regression(self) -> None:
        stack = self._start_stack()
        origin = stack['origin']
        state_box = stack['state_box']
        _ctx, page, errors, _ext = self._new_page(viewport={'width': 390, 'height': 844}, origin=origin)

        # 1. Anonymous visitor browsing channels, blogger, hotsearch, and opening an article -> ZERO /api/fav/* requests
        page.goto(f'{origin}/index.html')
        page.wait_for_selector('.feed-row[data-id="mit-news-ai:s1-translated-long"]')
        page.locator('.feed-row[data-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('#articleView.on')
        page.locator('#btnBack').click()
        page.locator('.tabbar button[data-view="blogger"]').click()
        page.wait_for_selector('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"]')
        page.locator('.tabbar button[data-view="hot"]').click()
        page.wait_for_selector('#hotHost .hot-list li')
        self.assertEqual(state_box['api_requests'], [], 'M11 violated: anonymous browsing triggered /api/fav/*')

        # 2. Undeployed backend returning 404 HTML -> silent graceful local-only fallback (PR #266 zero regression)
        state_box['api_mode'] = 'undeployed_404'
        page.locator('.tabbar button[data-view="channels"]').click()
        page.locator('.feed-row[data-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('#articleView.on')
        page.locator('#dFav').click()
        page.wait_for_function('() => document.querySelector("#dFav").getAttribute("aria-pressed") === "true"')
        page.locator('#btnBack').click()
        page.locator('.tabbar button[data-view="favorites"]').click()
        page.wait_for_selector('#view-favorites [data-item-id="mit-news-ai:s1-translated-long"]')
        self.assertEqual(page.locator('[data-vault-error]').count(), 0)
        self.assertEqual(page.locator('[data-vault-open-login]').count(), 0)
        self.assertIn('换手机或清理数据会消失', page.locator('[data-favorites-note]').inner_text())
        self.assertEqual(errors, [])

    def test_full_l2_e2e_vault_lifecycle_and_4_viewports_themes(self) -> None:
        stack = self._start_stack()
        origin = stack['origin']
        state_box = stack['state_box']
        site_live: Path = stack['site_live']

        _ctx, page, errors, external_requests = self._new_page(viewport={'width': 1440, 'height': 900}, origin=origin)
        page.goto(f'{origin}/index.html')
        page.wait_for_selector('.feed-row[data-id="mit-news-ai:s1-translated-long"]')

        # Open Favorites and log in via real L1 backend
        page.locator('.desk-nav button[data-desk-view="favorites"]').click()
        page.wait_for_selector('[data-vault-open-login]')
        page.locator('[data-vault-open-login]').click()
        page.fill('#vaultLoginPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-tab="active"].on')
        self.assertIn('DO 本地加密快照', page.locator('[data-vault-backup-line]').inner_text())

        # Entry 1 (#btnArtFav / #dFav): Save S1 translated long article with 5 local images + orig
        page.locator('.desk-nav button[data-desk-view="channels"]').click()
        page.locator('.feed-row[data-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('#articleView.on')
        page.locator('#btnArtFav').click()
        page.wait_for_function('() => document.querySelector("#btnArtFav").getAttribute("aria-pressed") === "true"')
        self.assertIn('已存正文 · 原文已存 · 图 5/5', page.locator('#toast').inner_text())

        # Entry 2 (keyboard shortcut S): Save S3 body_pending article
        page.locator('.feed-row[data-id="ieee-spectrum:s3-body-pending"]').click()
        page.wait_for_function('() => document.querySelector("#articleTitle").textContent.includes("固态电池")')
        page.keyboard.press('s')
        page.wait_for_function('() => document.querySelector("#btnArtFav").getAttribute("aria-pressed") === "true"')
        self.assertIn('正文待译，仅存摘要', page.locator('#toast').inner_text())

        # Entry 3 (article [data-favorite-button]): verify sync and save via article button on S3-refilled
        page.locator('.feed-row[data-id="ieee-spectrum:s3-body-refilled"]').click()
        page.wait_for_selector('#articleBody [data-favorite-button="ieee-spectrum:s3-body-refilled"]', state='attached')
        page.evaluate('() => document.querySelector("#articleBody [data-favorite-button]").click()')
        page.wait_for_function(
            '() => document.querySelector("#articleBody [data-favorite-button]").getAttribute("aria-pressed") === "true"'
        )

        # Entry 4 ([data-card-fav]): Blogger X post (S2: 0/2 local images) & Blog preview (S4: preview_only)
        page.locator('.desk-nav button[data-desk-view="blogger"]').click()
        page.wait_for_selector('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"] [data-card-fav]')
        page.locator('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"] [data-card-fav]').click()
        page.wait_for_function(
            '() => document.querySelector(\'.tweet.brow[data-id="x-karpathy:s2-x-remote-images"] [data-card-fav]\').getAttribute("aria-pressed") === "true"'
        )
        self.assertIn('图 0/2', page.locator('#toast').inner_text())

        # Switch to 精读 rhythm to save S4 preview-only blog post
        page.locator('#blRhythmTabs [data-rhythm="read"]').click()
        page.wait_for_selector('.tweet.brow[data-id="blog-codingnow:s4-preview-policy"] [data-card-fav]')
        page.locator('.tweet.brow[data-id="blog-codingnow:s4-preview-policy"] [data-card-fav]').click()
        page.wait_for_function(
            '() => document.querySelector(\'.tweet.brow[data-id="blog-codingnow:s4-preview-policy"] [data-card-fav]\').getAttribute("aria-pressed") === "true"'
        )
        self.assertIn('仅存预览', page.locator('#toast').inner_text())

        # Entry 5 (long-press / card menu data-menu="fav"): Hotsearch past-day (2026-12-21) item
        page.locator('.desk-nav button[data-desk-view="hot"]').click()
        page.wait_for_selector('#hotDates [data-hot-day="2026-12-21"]')
        page.locator('#hotDates [data-hot-day="2026-12-21"]').click()
        page.wait_for_selector('#hotHost .hot-list li')
        # Open card menu programmatically via contextmenu/longpress equivalent on first hot row
        page.evaluate("""() => {
          const li = document.querySelector('#hotHost .hot-list li');
          const evt = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 200, clientY: 200 });
          li.dispatchEvent(evt);
        }""")
        # If contextmenu does not open cardMenu, trigger touch long-press via real mouse or direct touchstart
        if not page.locator('#cardMenu.on').is_visible():
            page.evaluate("""() => {
              const li = document.querySelector('#hotHost .hot-list li');
              const t = new Touch({ identifier: 1, target: li, clientX: 200, clientY: 200 });
              li.dispatchEvent(new TouchEvent('touchstart', { touches: [t], targetTouches: [t], changedTouches: [t], bubbles: true }));
            }""")
            page.wait_for_selector('#cardMenu.on [data-menu="fav"]')
            page.evaluate("""() => {
              const li = document.querySelector('#hotHost .hot-list li');
              const t = new Touch({ identifier: 1, target: li, clientX: 200, clientY: 200 });
              li.dispatchEvent(new TouchEvent('touchend', { touches: [], targetTouches: [], changedTouches: [t], bubbles: true }));
            }""")
            page.wait_for_timeout(300)
        page.locator('#cardMenu [data-menu="fav"]').click()
        page.wait_for_function('() => document.querySelector("#toast").textContent.includes("仅存链接")')

        # ---- Cross-device + cleared localStorage + off-shelf snapshot re-read ----
        # Remove S1 and S2 from site_live AND site_prev so the public site no longer has them!
        for tree in (site_live, stack['site_prev']):
            idx_file = tree / 'rebang' / 'data' / 'id-index.json'
            idx_data = json.loads(idx_file.read_text(encoding='utf-8'))
            idx_data.pop('mit-news-ai:s1-translated-long', None)
            idx_data.pop('x-karpathy:s2-x-remote-images', None)
            idx_file.write_text(json.dumps(idx_data, ensure_ascii=False), encoding='utf-8')
            ch_file = tree / 'rebang' / 'data' / 'channel' / 'tech-ai' / 'page-1.json'
            if ch_file.is_file():
                ch_doc = json.loads(ch_file.read_text(encoding='utf-8'))
                ch_doc['items'] = [it for it in ch_doc['items'] if it.get('id') != 'mit-news-ai:s1-translated-long']
                ch_file.write_text(json.dumps(ch_doc, ensure_ascii=False), encoding='utf-8')

        # Simulate a second device (fresh BrowserContext, completely empty localStorage) logging in!
        _ctx2, page2, errors2, ext2 = self._new_page(viewport={'width': 1440, 'height': 900}, origin=origin)
        page2.goto(f'{origin}/index.html')
        page2.wait_for_selector('#app:not([aria-busy="true"])')
        page2.locator('.desk-nav button[data-desk-view="favorites"]').click()
        page2.wait_for_selector('[data-vault-open-login]')
        page2.locator('[data-vault-open-login]').click()
        page2.fill('#vaultLoginPw', self.PASSWORD)
        page2.locator('[data-vault-submit]').click()
        page2.wait_for_selector('[data-vault-item-id="mit-news-ai:s1-translated-long"]')

        # Re-read off-shelf S1 snapshot: verify 5/5 saved /api/fav/v1/media/<sha256> images exist and serve 200 with auth
        page2.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page2.wait_for_selector('.vault-snapshot-reader')
        img_stats = page2.evaluate("""async () => {
          const imgs = [...document.querySelectorAll('.vault-snapshot-reader img')];
          const out = [];
          for (const im of imgs) {
            const src = im.getAttribute('src') || '';
            const res = await fetch(src, { credentials: 'same-origin' });
            const buf = await res.arrayBuffer();
            out.push({
              src,
              status: res.status,
              ct: res.headers.get('content-type') || '',
              cc: res.headers.get('cache-control') || '',
              size: buf.byteLength,
            });
          }
          return out;
        }""")
        self.assertEqual(len(img_stats), 5)
        for st in img_stats:
            self.assertRegex(st['src'], r'^/api/fav/v1/media/[0-9a-f]{64}$')
            self.assertEqual(st['status'], 200, f'saved vault media status != 200: {st}')
            self.assertTrue(st['ct'].startswith('image/'), f'unexpected content-type: {st}')
            self.assertIn('no-store', st['cc'])
            self.assertGreater(st['size'], 0)

        # Toggle bilingual original inside snapshot reader
        page2.locator('#artLangToggle [data-lang-mode="orig"]').click()
        page2.wait_for_selector('#articleBody.is-orig-mode .art-orig.on')
        self.assertIn('原文快照', page2.locator('.art-orig.on').inner_text())
        page2.locator('#artLangToggle [data-lang-mode="zh"]').click()
        page2.wait_for_function('() => !document.querySelector("#articleBody").classList.contains("is-orig-mode")')

        # Re-read off-shelf S2 (X remote images): ZERO outbound image requests to example.test!
        ext2.clear()
        page2.locator('[data-vault-item-id="x-karpathy:s2-x-remote-images"]').click()
        page2.wait_for_selector('.vault-snapshot-reader [data-vault-media-status="remote_not_fetched"]')
        self.assertEqual(page2.locator('.vault-snapshot-reader img').count(), 0)
        self.assertEqual(page2.locator('.vault-snapshot-reader [data-vault-media-status="remote_not_fetched"]').count(), 2)
        self.assertEqual(ext2, [], f'remote_not_fetched leaked outbound requests: {ext2}')

        # ---- S3 Refill (body_pending -> full_body) ----
        # Update S3 in site_live so translated full body is now available
        ch_live_path = site_live / 'rebang' / 'data' / 'channel' / 'tech-ai' / 'page-1.json'
        ch_live = json.loads(ch_live_path.read_text(encoding='utf-8'))
        for it in ch_live['items']:
            if it.get('id') == 'ieee-spectrum:s3-body-pending':
                it['web_body_pending'] = False
                it['body'] = '补存后的完整译文正文，用于端到端验证。'
                it['blocks'] = [{'type': 'p', 'text': '补存后的完整译文正文，用于端到端验证。'}]
                it['translation']['body_pending'] = False
        ch_live_path.write_text(json.dumps(ch_live, ensure_ascii=False), encoding='utf-8')

        page2.locator('[data-vault-item-id="ieee-spectrum:s3-body-pending"]').click()
        page2.wait_for_selector('[data-vault-refill]')
        page2.locator('[data-vault-refill]').click()
        page2.wait_for_function(
            '() => document.querySelector(".vault-snapshot-reader").textContent.includes("补存后的完整译文正文")'
        )
        self.assertEqual(page2.locator('[data-vault-refill]').count(), 0)

        # ---- Trash & Restore (verify NO clear-all button in Trash) ----
        page2.locator('[data-vault-item-id="blog-codingnow:s4-preview-policy"] [data-vault-row-trash]').click()
        page2.wait_for_function('() => !document.querySelector(\'[data-vault-item-id="blog-codingnow:s4-preview-policy"]\')')
        page2.locator('[data-vault-tab="trashed"]').click()
        page2.wait_for_selector('[data-vault-item-id="blog-codingnow:s4-preview-policy"] [data-vault-row-restore]')
        self.assertNotIn('清空全部', page2.locator('#view-favorites').inner_text())
        page2.locator('[data-vault-item-id="blog-codingnow:s4-preview-policy"] [data-vault-row-restore]').click()
        page2.wait_for_function('() => !document.querySelector(\'[data-vault-item-id="blog-codingnow:s4-preview-policy"]\')')
        page2.locator('[data-vault-tab="active"]').click()
        page2.wait_for_selector('[data-vault-item-id="blog-codingnow:s4-preview-policy"]')

        # ---- Legacy local favorites import + identity reconciliation + localStorage untouched ----
        local_seed = json.dumps({
            'version': 1,
            'items': [
                {'id': 'mit-news-ai:s1-translated-long', 'title': '已存在条目'},
                {'id': 'legacy-off:card-1', 'title': '旧本机离线卡片', 'summary': '保留旧卡摘要', 'url': 'https://example.test/legacy-1'},
                'legacy-pure-id:only-id',
            ],
        }, ensure_ascii=False)
        page2.evaluate('(raw) => localStorage.setItem("rebang.favorites.v1", raw)', local_seed)
        page2.locator('[data-vault-open-import]').click()
        page2.wait_for_selector('[data-vault-import-local]')
        page2.locator('[data-vault-import-local]').click()
        page2.wait_for_selector('[data-vault-import-receipt][data-identity-ok="true"]')
        self.assertEqual(
            page2.evaluate('() => localStorage.getItem("rebang.favorites.v1")'),
            local_seed,
            'Import MUST keep original localStorage favorites untouched',
        )
        page2.locator('[data-vault-modal] [data-vault-modal-close]').first.click()

        # ---- Re-auth native streaming ZIP export ----
        page2.locator('[data-vault-open-export]').click()
        page2.wait_for_selector('#vaultReauthPw')
        page2.fill('#vaultReauthPw', self.PASSWORD)
        with page2.expect_download() as dl_info:
            page2.locator('[data-vault-submit]').click()
        dl = dl_info.value
        zip_path = stack['root'] / 'downloaded-export.zip'
        dl.save_as(str(zip_path))
        with zipfile.ZipFile(zip_path, 'r') as zf:
            names = set(zf.namelist())
            self.assertIn('manifest.json', names)
            self.assertIn('favorites.json', names)
            self.assertTrue(any(n.startswith('markdown/') for n in names))
            self.assertTrue(any(n.startswith('media/') for n in names))

        # ---- 4 Viewports × Light/Dark themes zero horizontal overflow & zero errors ----
        viewports = (
            (1440, 900),
            (768, 1024),
            (844, 390),
            (390, 844),
        )
        for vw, vh in viewports:
            page2.set_viewport_size({'width': vw, 'height': vh})
            for theme in ('light', 'dark'):
                page2.evaluate('(t) => { document.documentElement.dataset.theme = t; }', theme)
                page2.wait_for_timeout(80)
                overflow = page2.evaluate(
                    '() => document.documentElement.scrollWidth - document.documentElement.clientWidth'
                )
                self.assertLessEqual(
                    overflow, 1,
                    f'Horizontal overflow {overflow}px at {vw}x{vh} theme={theme}',
                )

        # ---- 401 session expired -> immediately masks private snapshot reader & shows login modal ----
        page2.set_viewport_size({'width': 1440, 'height': 900})
        page2.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page2.wait_for_selector('.vault-snapshot-reader')
        stack['app'].auth.revoke_all_sessions()
        # Trigger an authenticated read; 401 must immediately clear snapshot reader and show login modal
        page2.locator('[data-vault-item-id="x-karpathy:s2-x-remote-images"]').click()
        page2.wait_for_selector('[data-vault-modal] [data-vault-login-form]')
        self.assertEqual(page2.locator('.vault-snapshot-reader').count(), 0)
        self.assertIn('登录已过期', page2.locator('[data-vault-modal]').inner_text())
        # Re-login to verify recovery and proceed to 502 outage check
        page2.fill('#vaultLoginPw', self.PASSWORD)
        page2.locator('[data-vault-submit]').click()
        page2.wait_for_selector('[data-vault-tab="active"].on')

        # ---- Backend stopped (502) -> MUST display 「暂时没连上 · 重试」 and NEVER empty list ----
        state_box['api_mode'] = 'down_502'
        page2.reload()
        page2.wait_for_selector('#app:not([aria-busy="true"])')
        page2.locator('.desk-nav button[data-desk-view="favorites"]').click()
        page2.wait_for_selector('[data-vault-error]')
        self.assertIn('暂时没连上 · 重试', page2.locator('[data-vault-error]').inner_text())
        self.assertEqual(page2.locator('[data-vault-empty]').count(), 0)

        self.assertEqual(errors, [])
        self.assertEqual(errors2, [])

    def test_r1_blockers_b1_b2_b3_b4_browser_regressions(self) -> None:
        stack = self._start_stack()
        origin = stack['origin']
        state_box = stack['state_box']
        state_box['delays'] = {}

        _ctx, page, errors, _ext = self._new_page(viewport={'width': 1440, 'height': 900}, origin=origin)
        page.goto(f'{origin}/index.html')
        page.wait_for_selector('.feed-row[data-id="mit-news-ai:s1-translated-long"]')

        # Login & save S1 so we have a real snapshot with saved media
        page.locator('.desk-nav button[data-desk-view="favorites"]').click()
        page.wait_for_selector('[data-vault-open-login]')
        page.locator('[data-vault-open-login]').click()
        page.fill('#vaultLoginPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-tab="active"].on')

        page.locator('.desk-nav button[data-desk-view="channels"]').click()
        page.locator('.feed-row[data-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('#articleView.on')
        page.locator('#btnArtFav').click()
        page.wait_for_function('() => document.querySelector("#btnArtFav").getAttribute("aria-pressed") === "true"')

        # ---- B1: nginx 429 HTML & 429 JSON must preserve login + hint and recover without full page refresh ----
        page.locator('.desk-nav button[data-desk-view="favorites"]').click()
        page.wait_for_selector('[data-vault-item-id="mit-news-ai:s1-translated-long"]')
        page.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('.vault-snapshot-reader')

        for rl_mode in ('rate_limit_429_html', 'rate_limit_429_json'):
            state_box['api_mode'] = rl_mode
            page.evaluate("""() => {
              Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_selector('[data-vault-error][data-vault-rate-limited="1"]')
            self.assertIn('请求过于频繁', page.locator('[data-vault-error]').inner_text())
            self.assertEqual(page.evaluate('() => localStorage.getItem("sg_fav_vault_hint_v1")'), '1')
            self.assertTrue(page.evaluate('() => window.RebangFavVault.getSharedClient().authenticated'))
            self.assertNotEqual(page.evaluate('() => window.RebangFavVault.getSharedClient().availability'), 'unavailable')
            # Lift rate limit & retry without reloading page
            state_box['api_mode'] = 'live'
            page.locator('[data-vault-retry]').click()
            page.wait_for_selector('[data-vault-item-id="mit-news-ai:s1-translated-long"]')

        # ---- B3: /export/ticket & /auth/revoke-all distinguish AUTH_FAILED (wrong pw) vs UNAUTHORIZED (expired) ----
        page.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('.vault-snapshot-reader')

        # B3a: export wrong password -> stays logged in, snapshot stays visible, shows 密码不正确
        page.locator('[data-vault-open-export]').click()
        page.wait_for_selector('#vaultReauthPw')
        page.fill('#vaultReauthPw', 'wrong-password-12345')
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-form-err]:not([hidden])')
        self.assertIn('密码不正确', page.locator('[data-vault-form-err]').inner_text())
        self.assertTrue(page.evaluate('() => window.RebangFavVault.getSharedClient().authenticated'))
        self.assertEqual(page.locator('.vault-snapshot-reader').count(), 1)
        page.locator('[data-vault-modal-close]').first.click()

        # B3b: export when session expired -> masks reader, clears vault list DOM, opens login modal (NOT 密码不正确)
        page.locator('[data-vault-open-export]').click()
        page.wait_for_selector('#vaultReauthPw')
        stack['app'].auth.revoke_all_sessions()
        page.fill('#vaultReauthPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-modal] [data-vault-login-form]')
        self.assertIn('登录已过期', page.locator('[data-vault-modal]').inner_text())
        self.assertEqual(page.locator('.vault-snapshot-reader').count(), 0)
        self.assertEqual(page.locator('[data-vault-list] [data-vault-fav-id]').count(), 0)
        # Re-login
        page.fill('#vaultLoginPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-item-id="mit-news-ai:s1-translated-long"]')

        # B3c: revoke-all wrong password -> stays logged in; expired -> opens login modal & masks reader
        page.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('.vault-snapshot-reader')
        page.locator('[data-vault-open-revoke]').click()
        page.wait_for_selector('#vaultReauthPw')
        page.fill('#vaultReauthPw', 'wrong-password-12345')
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-form-err]:not([hidden])')
        self.assertIn('密码不正确', page.locator('[data-vault-form-err]').inner_text())
        self.assertTrue(page.evaluate('() => window.RebangFavVault.getSharedClient().authenticated'))
        stack['app'].auth.revoke_all_sessions()
        page.fill('#vaultReauthPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-modal] [data-vault-login-form]')
        self.assertIn('登录已过期', page.locator('[data-vault-modal]').inner_text())
        self.assertEqual(page.locator('.vault-snapshot-reader').count(), 0)
        # Re-login
        page.fill('#vaultLoginPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-item-id="mit-news-ai:s1-translated-long"]')

        # ---- B4 (R4): Lightbox #zoomView showing private /api/fav/v1/media/<sha256> MUST close on expiry & logout ----
        page.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('.vault-snapshot-reader img[data-zoom]')
        page.locator('.vault-snapshot-reader img[data-zoom]').first.click()
        page.wait_for_selector('#zoomView.on #zoomStage img[src^="/api/fav/v1/media/"]')
        # Expire session and trigger an authenticated call
        stack['app'].auth.revoke_all_sessions()
        page.evaluate('() => window.RebangFavVault.getSharedClient().syncState({ force: true })')
        page.wait_for_selector('[data-vault-modal] [data-vault-login-form]')
        self.assertFalse(page.locator('#zoomView').is_visible())
        self.assertEqual(page.locator('#zoomStage img').count(), 0)
        self.assertEqual(page.locator('.vault-snapshot-reader').count(), 0)
        self.assertEqual(page.locator('[data-vault-list] [data-vault-fav-id]').count(), 0)
        # Re-login
        page.fill('#vaultLoginPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-item-id="mit-news-ai:s1-translated-long"]')

        # ---- B4 (R5): In-flight delayed getItem must be discarded after logout (never re-renders snapshot) ----
        state_box['delays'] = {'/api/fav/v1/items/': 0.8}
        page.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_timeout(120)
        page.locator('[data-vault-logout]').click()
        page.wait_for_selector('[data-vault-open-login]')
        # Wait past the 0.8s delayed getItem response
        page.wait_for_timeout(1100)
        state_box['delays'] = {}
        self.assertEqual(page.locator('.vault-snapshot-reader').count(), 0)
        self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(page.locator('[data-vault-list] [data-vault-fav-id]').count(), 0)

        # ---- B1 (404 while logged in closes reader & lightbox) ----
        page.locator('[data-vault-open-login]').click()
        page.fill('#vaultLoginPw', self.PASSWORD)
        page.locator('[data-vault-submit]').click()
        page.wait_for_selector('[data-vault-item-id="mit-news-ai:s1-translated-long"]')
        page.locator('[data-vault-item-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('.vault-snapshot-reader')
        state_box['api_mode'] = 'undeployed_404'
        page.evaluate('() => window.RebangFavVault.getSharedClient().probeStatus({ force: true })')
        page.wait_for_function('() => document.querySelectorAll(".vault-snapshot-reader").length === 0')
        self.assertEqual(page.locator('[data-vault-list] [data-vault-fav-id]').count(), 0)
        state_box['api_mode'] = 'live'

        # ---- B2 (R2): Logged-in cookie restores session -> backend 502 -> reload -> all 5 entry points MUST NOT write localStorage or light star ----
        page.reload()
        page.wait_for_selector('#app:not([aria-busy="true"])')
        page.locator('.desk-nav button[data-desk-view="favorites"]').click()
        page.wait_for_selector('[data-vault-tab="active"].on')
        page.evaluate('() => localStorage.removeItem("rebang.favorites.v1")')

        state_box['api_mode'] = 'down_502'
        page.reload()
        page.wait_for_selector('.feed-row[data-id="mit-news-ai:s1-translated-long"]')
        page.wait_for_function('() => window.RebangFavVault.getSharedClient().serviceError === true')

        # 1) #btnArtFav
        page.locator('.feed-row[data-id="mit-news-ai:s1-translated-long"]').click()
        page.wait_for_selector('#articleView.on')
        page.locator('#btnArtFav').click()
        page.wait_for_function('() => document.querySelector("#toast").textContent.includes("没连上，联网后再点")')
        self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'false')
        self.assertIsNone(page.evaluate('() => localStorage.getItem("rebang.favorites.v1")'))

        # 2) Keyboard shortcut S
        page.keyboard.press('s')
        page.wait_for_timeout(100)
        self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'false')
        self.assertIsNone(page.evaluate('() => localStorage.getItem("rebang.favorites.v1")'))

        # 3) Article [data-favorite-button]
        page.evaluate('() => document.querySelector("#articleBody [data-favorite-button]").click()')
        page.wait_for_timeout(100)
        self.assertEqual(
            page.evaluate('() => document.querySelector("#articleBody [data-favorite-button]").getAttribute("aria-pressed")'),
            'false',
        )
        self.assertIsNone(page.evaluate('() => localStorage.getItem("rebang.favorites.v1")'))

        # 4) Card button [data-card-fav]
        page.locator('.desk-nav button[data-desk-view="blogger"]').click()
        page.wait_for_selector('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"] [data-card-fav]')
        page.locator('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"] [data-card-fav]').click()
        page.wait_for_timeout(100)
        self.assertEqual(
            page.locator('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"] [data-card-fav]').get_attribute('aria-pressed'),
            'false',
        )
        self.assertIsNone(page.evaluate('() => localStorage.getItem("rebang.favorites.v1")'))

        # 5) Long-press menu [data-menu="fav"]
        page.evaluate("""() => {
          const card = document.querySelector('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"]');
          const t = new Touch({ identifier: 2, target: card, clientX: 200, clientY: 200 });
          card.dispatchEvent(new TouchEvent('touchstart', { touches: [t], targetTouches: [t], changedTouches: [t], bubbles: true }));
        }""")
        page.wait_for_selector('#cardMenu.on [data-menu="fav"]')
        page.evaluate("""() => {
          const card = document.querySelector('.tweet.brow[data-id="x-karpathy:s2-x-remote-images"]');
          const t = new Touch({ identifier: 2, target: card, clientX: 200, clientY: 200 });
          card.dispatchEvent(new TouchEvent('touchend', { touches: [], targetTouches: [], changedTouches: [t], bubbles: true }));
        }""")
        page.wait_for_timeout(300)
        page.locator('#cardMenu [data-menu="fav"]').click()
        page.wait_for_timeout(100)
        self.assertIsNone(page.evaluate('() => localStorage.getItem("rebang.favorites.v1")'))

        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
