"""首次进入收藏页时，按下与松开之间恰好触发异步刷新不丢点击的真实浏览器回归测试。

背景（item:1028 / e19077）：
- 首次进入 #view-favorites 时，favorites.js 会异步探测 /api/fav/v1/auth/status 并解析单条本机收藏状态；
- 旧实现在 probeStatus 返回 404（availability_changed）或 200 未登录（auth_changed）时无条件整表
  refreshLocal() 重写 [data-favorites-list].innerHTML，并在 200 未登录时同步插入 .vault-anon-bar
  把下方列表整体顶下，导致用户在按下与松开之间恰好撞上刷新时丢失本次点击；
- checkSingleNode() 在按下与松开之间直接 node.outerHTML 替换节点同样会丢点击。

全部使用离线合成数据，通过 Playwright route 精确控制异步响应落地在 pointerdown 与 pointerup 之间。
"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

from rebang.site import builder

NOW = datetime(2026, 12, 8, 2, 30, tzinfo=timezone.utc)


def _sample_news():
    return [
        {
            'id': f'bbc-world:fav-{n}',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC World',
            'title': f'合成收藏测试新闻 {n}',
            'summary': f'这是第 {n} 条合成新闻摘要。',
            'body': f'这是第 {n} 条合成新闻的完整正文内容，用于验证收藏页点击后正常进入详情页。',
            'url': f'https://example.test/fav/{n}',
            'published_at': f'2026-12-08T02:{20 - n:02d}:00Z',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        }
        for n in range(4)
    ]


class FavoritesFirstOpenClickBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'
        (in_dir / 'ingest.json').write_text(
            json.dumps({
                'schema': 'rebang.items/1',
                'producer': 'ingest',
                'generated_at': NOW.isoformat(),
                'items': _sample_news(),
            }),
            encoding='utf-8',
        )
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(
        self,
        width: int,
        *,
        auth_mode: str = '404',
        hold_auth: bool = False,
        hold_id_index: bool = False,
        seed_favorites: list[dict] | None = None,
        scheme: str = 'light',
    ):
        """打开合成站并可精确控制 /api/fav/v1/auth/status 与 data/id-index.json 的放行时机。"""
        mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': 844 if mobile else 900},
            is_mobile=mobile,
            has_touch=mobile,
            color_scheme=scheme,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        if seed_favorites is not None:
            payload = json.dumps({'version': 1, 'items': seed_favorites}, ensure_ascii=False)
            ctx.add_init_script(f"localStorage.setItem('rebang.favorites.v1', {json.dumps(payload)});")

        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        state = {
            'auth_seen': threading.Event(),
            'auth_routes': [],
            'auth_mode': auth_mode,
            'hold_auth': hold_auth,
            'id_index_seen': threading.Event(),
            'id_index_routes': [],
            'hold_id_index': hold_id_index,
        }

        def fulfill_auth(route):
            mode = state['auth_mode']
            if mode == '404':
                route.fulfill(status=404, body='<html>404</html>', content_type='text/html; charset=utf-8')
            elif mode == 'anon_200':
                route.fulfill(
                    status=200,
                    json={'authenticated': False},
                    content_type='application/json; charset=utf-8',
                )
            elif mode == 'authed_200':
                route.fulfill(
                    status=200,
                    json={'authenticated': True, 'server_rev': 1, 'last_local_backup_at': None, 'disk_guard': {'active': False}},
                    content_type='application/json; charset=utf-8',
                )
            else:
                route.fulfill(status=500, body='err', content_type='text/plain')

        def fulfill_static(route, rel: str):
            path = self.out / rel
            route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            if url.path == '/api/fav/v1/auth/status':
                state['auth_seen'].set()
                if state['hold_auth']:
                    state['auth_routes'].append(route)
                    return
                return fulfill_auth(route)
            if url.path == '/api/fav/v1/state':
                return route.fulfill(
                    status=200,
                    json={
                        'server_rev': 1,
                        'items': [{
                            'favorite_id': 'fav_000000000000000000000001',
                            'item_type': 'news',
                            'item_id': 'bbc-world:fav-0',
                            'canonical_url': 'https://example.test/fav/0',
                            'state': 'active',
                            'rev': 1,
                            'completeness': 'full_body',
                        }],
                    },
                    content_type='application/json; charset=utf-8',
                )
            if url.path == '/api/fav/v1/items':
                if state['auth_mode'] == '401_expired':
                    return route.fulfill(
                        status=401,
                        json={'error': 'UNAUTHORIZED'},
                        content_type='application/json; charset=utf-8',
                    )
                return route.fulfill(
                    status=200,
                    json={
                        'server_rev': 1,
                        'next_cursor': None,
                        'items': [{
                            'favorite_id': 'fav_000000000000000000000001',
                            'item_type': 'news',
                            'item_id': 'bbc-world:fav-0',
                            'title': '私库测试条目',
                            'source_id': 'bbc-world',
                            'source_name': 'BBC World',
                            'state': 'active',
                            'rev': 1,
                            'completeness': 'full_body',
                        }],
                    },
                    content_type='application/json; charset=utf-8',
                )
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if rel == 'data/id-index.json':
                state['id_index_seen'].set()
                if state['hold_id_index']:
                    state['id_index_routes'].append((route, rel))
                    return
            return fulfill_static(route, rel)

        def release_auth():
            state['hold_auth'] = False
            while state['auth_routes']:
                fulfill_auth(state['auth_routes'].pop(0))

        def release_id_index():
            state['hold_id_index'] = False
            while state['id_index_routes']:
                r, rel = state['id_index_routes'].pop(0)
                fulfill_static(r, rel)

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.release_auth = release_auth
        page.release_id_index = release_id_index
        page.route_state = state
        return page

    def _open_favorites_tab(self, page):
        mobile = page.viewport_size['width'] < 960
        page.locator('.tabbar [data-view=favorites]' if mobile else '.desk-nav [data-desk-view=favorites]').click()
        page.wait_for_selector('#view-favorites.on')

    def _wait_probe_settled(self, page):
        page.wait_for_function(
            "() => { const v = window.RebangFavVault?.getSharedClient?.(); return !v || (v.availability !== 'unknown' && !v.probing); }"
        )

    def test_empty_browse_click_survives_probe_404_between_down_and_up(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self._open(width, auth_mode='404', hold_auth=True)
                self._open_favorites_tab(page)
                self.assertTrue(page.route_state['auth_seen'].wait(timeout=3.0))

                btn = page.locator('#view-favorites [data-favorites-browse]')
                box = btn.bounding_box()
                self.assertIsNotNone(box)
                cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

                # 在按下与松开之间放行 404 探测结果
                page.mouse.move(cx, cy)
                page.mouse.down()
                page.release_auth()
                self._wait_probe_settled(page)
                page.wait_for_timeout(50)
                page.mouse.up()

                page.wait_for_selector('#view-channels.on')

    def test_empty_browse_click_survives_probe_anon_200_and_bar_appears_after(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self._open(width, auth_mode='anon_200', hold_auth=True)
                self._open_favorites_tab(page)
                self.assertTrue(page.route_state['auth_seen'].wait(timeout=3.0))

                btn = page.locator('#view-favorites [data-favorites-browse]')
                box = btn.bounding_box()
                self.assertIsNotNone(box)
                cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

                # 在按下与松开之间放行 200 未登录探测（正常会显示 .vault-anon-bar 登录栏）
                page.mouse.move(cx, cy)
                page.mouse.down()
                page.release_auth()
                self._wait_probe_settled(page)
                page.wait_for_timeout(50)
                page.mouse.up()

                page.wait_for_selector('#view-channels.on')
                # 再回到收藏页时，登录入口应正常可见（暂缓的头部更新已落地）
                self._open_favorites_tab(page)
                page.wait_for_selector('#view-favorites [data-vault-open-login]')

    def test_saved_card_click_survives_probe_between_down_and_up(self):
        seed = [{
            'id': 'bbc-world:fav-0',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC World',
            'title': '合成收藏测试新闻 0',
            'summary': '这是第 0 条合成新闻摘要。',
            'url': 'https://example.test/fav/0',
            'published_at': '2026-12-08T02:20:00Z',
            'saved_at': '2026-12-08T02:25:00Z',
            'lang': 'zh',
            'translated': False,
        }]
        for auth_mode in ('404', 'anon_200'):
            for width in (390, 1440):
                with self.subTest(auth_mode=auth_mode, width=width):
                    page = self._open(width, auth_mode=auth_mode, hold_auth=True, seed_favorites=seed)
                    self._open_favorites_tab(page)
                    self.assertTrue(page.route_state['auth_seen'].wait(timeout=3.0))
                    # 等单条在线检查落定后再测探针刷新，确保按下目标本身是可打开卡片
                    card = page.locator('#view-favorites [data-item-id="bbc-world:fav-0"]:not([data-favorite-unavailable])')
                    card.wait_for()
                    box = card.bounding_box()
                    self.assertIsNotNone(box)
                    cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

                    page.mouse.move(cx, cy)
                    page.mouse.down()
                    page.release_auth()
                    self._wait_probe_settled(page)
                    page.wait_for_timeout(50)
                    page.mouse.up()

                    page.wait_for_selector('#articleView.on')
                    self.assertIn('合成收藏测试新闻 0', page.locator('#articleBody').inner_text())

    def test_checking_remove_click_survives_async_resolve_between_down_and_up(self):
        # 一条不在当前已加载频道内存缓存里的收藏，会走 data/id-index.json 异步解析
        seed = [{
            'id': 'off-channel:pending-1',
            'kind': 'news',
            'channel': 'other',
            'source_id': 'other-src',
            'source_name': '合成来源',
            'title': '等待解析的收藏条目',
            'summary': '摘要',
            'url': 'https://example.test/pending/1',
            'published_at': '2026-12-08T02:10:00Z',
            'saved_at': '2026-12-08T02:25:00Z',
            'lang': 'zh',
            'translated': False,
        }]
        page = self._open(1440, auth_mode='404', hold_auth=False, hold_id_index=True, seed_favorites=seed)
        self._open_favorites_tab(page)
        self._wait_probe_settled(page)
        self.assertTrue(page.route_state['id_index_seen'].wait(timeout=3.0))

        remove_btn = page.locator('#view-favorites [data-item-id="off-channel:pending-1"] [data-remove-favorite]')
        remove_btn.wait_for()
        box = remove_btn.bounding_box()
        self.assertIsNotNone(box)
        cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

        # 按下「取消收藏」期间放行 id-index.json，使 resolveItemStatus 返回（旧实现会立刻 outerHTML 替换节点导致丢点击）
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.release_id_index()
        page.wait_for_timeout(80)
        page.mouse.up()

        page.wait_for_selector('#view-favorites [data-favorites-empty]')
        self.assertEqual(page.evaluate("() => RebangFavorites.load().length"), 0)

    def test_pointer_cancel_or_drag_off_flushes_deferred_header_without_stuck_state(self):
        page = self._open(1440, auth_mode='anon_200', hold_auth=True)
        self._open_favorites_tab(page)
        self.assertTrue(page.route_state['auth_seen'].wait(timeout=3.0))

        btn = page.locator('#view-favorites [data-favorites-browse]')
        box = btn.bounding_box()
        cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

        # 按下后放行探测，然后拖出按钮外松开：不误触发点击，且暂缓的登录栏必须立即渲染出来
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.release_auth()
        self._wait_probe_settled(page)
        page.wait_for_timeout(50)
        page.mouse.move(2, 2)
        page.mouse.up()

        page.wait_for_selector('#view-favorites [data-vault-open-login]')
        self.assertTrue(page.locator('#view-favorites.on').is_visible())

    def test_security_404_downgrade_clears_vault_dom_immediately_even_while_pressed(self):
        page = self._open(1440, auth_mode='authed_200', hold_auth=False)
        self._open_favorites_tab(page)
        page.wait_for_selector('#view-favorites [data-vault-fav-id="fav_000000000000000000000001"]')

        row = page.locator('#view-favorites [data-vault-fav-id="fav_000000000000000000000001"]')
        box = row.bounding_box()
        cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

        # 按住私库列表条目时服务端突变为 404 未部署：敏感私库列表必须立刻清空，绝不延迟残留
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.route_state['auth_mode'] = '404'
        page.evaluate("() => window.RebangFavVault.getSharedClient().probeStatus({ force: true })")
        page.wait_for_function("() => document.querySelectorAll('#view-favorites [data-vault-fav-id]').length === 0")
        page.mouse.up()

    def test_mobile_real_touch_tap_survives_probe_between_touchstart_and_touchend(self):
        for auth_mode in ('404', 'anon_200'):
            with self.subTest(auth_mode=auth_mode):
                page = self._open(390, auth_mode=auth_mode, hold_auth=True)
                self._open_favorites_tab(page)
                self.assertTrue(page.route_state['auth_seen'].wait(timeout=3.0))

                btn = page.locator('#view-favorites [data-favorites-browse]')
                box = btn.bounding_box()
                self.assertIsNotNone(box)
                cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

                cdp = page.context.new_cdp_session(page)
                cdp.send('Input.dispatchTouchEvent', {
                    'type': 'touchStart',
                    'touchPoints': [{'x': cx, 'y': cy, 'id': 1}],
                })
                page.release_auth()
                self._wait_probe_settled(page)
                page.wait_for_timeout(50)
                cdp.send('Input.dispatchTouchEvent', {
                    'type': 'touchEnd',
                    'touchPoints': [],
                })

                page.wait_for_selector('#view-channels.on')
                if auth_mode == 'anon_200':
                    self._open_favorites_tab(page)
                    page.wait_for_selector('#view-favorites [data-vault-open-login]')

    def test_empty_browse_click_survives_probe_authed_200_and_switches_to_vault_after(self):
        page = self._open(1440, auth_mode='authed_200', hold_auth=True)
        self._open_favorites_tab(page)
        self.assertTrue(page.route_state['auth_seen'].wait(timeout=3.0))

        btn = page.locator('#view-favorites [data-favorites-browse]')
        box = btn.bounding_box()
        self.assertIsNotNone(box)
        cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

        page.mouse.move(cx, cy)
        page.mouse.down()
        page.release_auth()
        self._wait_probe_settled(page)
        page.wait_for_timeout(50)
        page.mouse.up()

        page.wait_for_selector('#view-channels.on')
        self._open_favorites_tab(page)
        page.wait_for_selector('#view-favorites [data-vault-fav-id="fav_000000000000000000000001"]')


if __name__ == '__main__':
    unittest.main()
