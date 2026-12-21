"""item:879 工具与项目子分组加载与跨构建恢复 + .sg-grid-4 严格 50/50 回归浏览器测试（全离线合成数据）。"""

from datetime import datetime, timedelta, timezone
import json
import mimetypes
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from rebang.site import builder

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 21, 13, 20, 0, tzinfo=BEIJING)


def _news(
    idx: int,
    channel: str,
    source_id: str,
    source_name: str,
    title: str,
    *,
    pub_offset_min: int = 0,
    lang: str = 'zh',
) -> dict:
    pub = (NOW - timedelta(minutes=idx * 5 + pub_offset_min)).isoformat()
    return {
        'id': f'{source_id}:t879-{channel}-{idx}',
        'kind': 'news',
        'channel': channel,
        'source_id': source_id,
        'source_name': source_name,
        'title': title,
        'summary': f'{title}——合成摘要内容。',
        'body': f'{title} 正文段落。',
        'url': f'https://example.test/{channel}/{source_id}/{idx}',
        'published_at': pub,
        'fetched_at': NOW.isoformat(),
        'lang': lang,
    }


def _build_site(root: Path, suffix: str, now: datetime) -> Path:
    in_dir = root / f'in-{suffix}'
    out_dir = root / f'site-{suffix}'
    in_dir.mkdir(parents=True, exist_ok=True)
    news = []
    # current 频道放 35 条以生成 page-1 + page-2，测试跨版本分页恢复
    for i in range(35):
        news.append(_news(i, 'current', 'bbc-zh', 'BBC 中文', f'[{suffix}] 时事新闻第 {i + 1} 条'))
    # tech-ai 频道模拟现网 02/03/04/05 长标题压力样本，验证 .sg-grid-4 严格 50/50
    tech_titles = [
        ('mit-news-ai', 'MIT News AI', f'[{suffix}] 01 科技与 AI 头条样本'),
        ('meituan-tech', '美团技术团队', f'[{suffix}] 从代码生成到可信交付：美团 AIDE 数据研发 Agent 工程化落地实践与评测体系全解析'),
        ('meituan-tech', '美团技术团队', f'[{suffix}] 《Agent评测白皮书》系列02：商家 AI 助手的评测维度设计与自动化回放验证'),
        ('mit-news-ai', 'MIT News AI', f'[{suffix}] 加州强制大型科技公司为媒体内容加注标签以揭示深度伪造并明确合规追责口径'),
        ('ieee-spectrum', 'IEEE Spectrum', f'[{suffix}] Concerto Biosciences 正在挖掘微生物群落协同机制 super-long-unbroken-token-check-123456'),
        ('github-blog', 'GitHub Blog', f'[{suffix}] 06 编号列表常规条目'),
    ]
    for i, (sid, sname, title) in enumerate(tech_titles):
        news.append(_news(i, 'tech-ai', sid, sname, title))
    # tools 频道覆盖三个子分组：official-blog / cookbook / oss-tools
    news.extend([
        _news(1, 'tools', 'openai-blog', 'OpenAI Blog', f'[{suffix}] 模型官方样本 A：推理模型更新'),
        _news(2, 'tools', 'google-blog', 'Google Blog', f'[{suffix}] 模型官方样本 B：多模态架构进展'),
        _news(3, 'tools', 'claude-cookbooks', 'Claude Cookbooks', f'[{suffix}] Cookbook 样本：工具调用工作流'),
        _news(4, 'tools', 'github-trending', 'GitHub Trending', f'[{suffix}] 开源工具样本 A：agent-eval-kit'),
        _news(5, 'tools', 'selfhst', 'selfh.st', f'[{suffix}] 开源工具样本 B：自托管导航更新'),
    ])
    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1',
        'producer': 'ingest',
        'generated_at': now.isoformat(),
        'items': news,
    }), encoding='utf-8')
    (in_dir / 'hotsearch.json').write_text(json.dumps({
        'schema': 'rebang.hotsearch/1',
        'generated_at': now.isoformat(),
        'providers': [{
            'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': now.isoformat(),
            'items': [{'rank': 1, 'title': f'[{suffix}] 合成热搜', 'url': 'https://example.test/hot/1'}],
        }],
    }), encoding='utf-8')
    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
        builder.build(out_dir, in_dir, now=now, hot_archive_dir=root / f'hot-{suffix}', brief_archive_dir=root / f'brief-{suffix}')
    return out_dir


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class ToolsGroupLoadAndGrid4BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        cls.site_v1 = _build_site(root, 'v1', NOW)
        cls.site_v2 = _build_site(root, 'v2', NOW + timedelta(hours=1))
        cls.site_v3 = _build_site(root, 'v3', NOW + timedelta(hours=2))
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width: int, height: int, *, touch: bool = False, handler=None):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            is_mobile=touch,
            has_touch=touch,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
        page.on('console', lambda m: errors.append(f'console.error: {m.text}') if m.type == 'error' else None)

        state = {'site': self.site_v1}

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            if handler is not None and handler(route, url, state):
                return
            rel = unquote(url.path).lstrip('/') or 'index.html'
            fp = state['site'] / rel
            route.fulfill(
                status=200 if fp.is_file() else 404,
                body=fp.read_bytes() if fp.is_file() else b'',
                content_type=mimetypes.guess_type(str(fp))[0] or 'application/octet-stream',
            )

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page, errors, state

    @staticmethod
    def _click_channel(page, ch_name: str):
        btns = page.locator(f'button:has-text("{ch_name}")')
        for i in range(btns.count()):
            if btns.nth(i).is_visible():
                btns.nth(i).click()
                return
        raise AssertionError(f'未找到可见频道按钮: {ch_name}')

    def test_tools_subgroups_load_cleanly_on_desktop_and_mobile(self):
        for width, height, touch in ((1440, 900, False), (390, 844, True)):
            with self.subTest(viewport=f'{width}x{height}'):
                page, errors, _ = self._open(width, height, touch=touch)
                self._click_channel(page, '工具与项目')
                page.locator('#chGroupBar:not([hidden])').wait_for(state='visible')
                sec = page.locator('.ch-sec[data-ch="tools"]')
                self.assertEqual(sec.locator('.feed-row').count(), 5)
                self.assertEqual(sec.locator('.load-err').count(), 0)

                for group_id, expected_count, expected_text in (
                    ('official-blog', 2, '模型官方样本 A'),
                    ('cookbook', 1, 'Cookbook 样本'),
                    ('oss-tools', 2, '开源工具样本 A'),
                    ('', 5, '模型官方样本 A'),
                ):
                    page.locator(f'#chGroupBar button[data-ch-group="{group_id}"]').click()
                    page.wait_for_function(
                        """([gid, n]) => {
                            const btn = document.querySelector(`#chGroupBar button[data-ch-group="${gid}"]`);
                            const rows = document.querySelectorAll('.ch-sec[data-ch="tools"] .feed-row');
                            return Boolean(btn && btn.classList.contains('on') && rows.length === n);
                        }""",
                        arg=[group_id, expected_count],
                    )
                    self.assertEqual(sec.locator('.load-err').count(), 0)
                    self.assertIn(expected_text, sec.inner_text())

                self.assertEqual(errors, [])

    def test_tools_subgroups_auto_recover_when_server_publishes_new_build(self):
        """复现现网根因：页面在 v1 打开，服务端整点换版到 v2 后点击工具子分组，自动无感升级并渲染 v2。"""
        page, errors, state = self._open(1440, 900)
        self._click_channel(page, '工具与项目')
        page.locator('#chGroupBar:not([hidden])').wait_for(state='visible')
        sec = page.locator('.ch-sec[data-ch="tools"]')
        self.assertIn('[v1]', sec.inner_text())

        # 模拟整点发布：服务端已切换到 site_v2（新 publication_id），浏览器标签仍停留在 v1
        state['site'] = self.site_v2

        page.locator('#chGroupBar button[data-ch-group="official-blog"]').click()
        page.wait_for_function("""() => {
            const btn = document.querySelector('#chGroupBar button[data-ch-group="official-blog"]');
            const sec = document.querySelector('.ch-sec[data-ch="tools"]');
            return Boolean(btn && btn.classList.contains('on') && sec && sec.textContent.includes('[v2] 模型官方样本 A'));
        }""")
        self.assertEqual(sec.locator('.load-err').count(), 0)
        self.assertEqual(sec.locator('.feed-row').count(), 2)

        # 继续切换 Cookbook、开源工具与全部，均无缝渲染 v2 且零报错
        for gid, count, snippet in (
            ('cookbook', 1, '[v2] Cookbook 样本'),
            ('oss-tools', 2, '[v2] 开源工具样本 A'),
            ('', 5, '[v2] 模型官方样本 A'),
        ):
            page.locator(f'#chGroupBar button[data-ch-group="{gid}"]').click()
            page.wait_for_function(
                """([g, n, txt]) => {
                    const sec = document.querySelector('.ch-sec[data-ch="tools"]');
                    const btn = document.querySelector(`#chGroupBar button[data-ch-group="${g}"]`);
                    return Boolean(btn && btn.classList.contains('on') && sec && sec.querySelectorAll('.feed-row').length === n && sec.textContent.includes(txt));
                }""",
                arg=[gid, count, snippet],
            )
            self.assertEqual(sec.locator('.load-err').count(), 0)
        self.assertEqual(errors, [])

    def test_manual_retry_recovers_after_transient_error_and_build_rollout(self):
        """短暂 503 后服务端又换版到 v3，点击「再试一次」必须能刷新版本并恢复加载。"""
        fail_cookbook = {'active': True}

        def handler(route, url, _state):
            if url.path.endswith('/data/channel/tools/g-cookbook/page-1.json') and fail_cookbook['active']:
                route.fulfill(status=503, body='unavailable')
                return True
            return False

        page, errors, state = self._open(1440, 900, handler=handler)
        self._click_channel(page, '工具与项目')
        page.locator('#chGroupBar button[data-ch-group="cookbook"]').click()
        sec = page.locator('.ch-sec[data-ch="tools"]')
        sec.locator('.load-err [data-retry="tools"][data-retry-group="cookbook"]').wait_for(state='visible')

        # 网络恢复同时服务端已发布 v3
        fail_cookbook['active'] = False
        state['site'] = self.site_v3
        sec.locator('.load-err [data-retry="tools"][data-retry-group="cookbook"]').click()
        page.wait_for_function("""() => {
            const sec = document.querySelector('.ch-sec[data-ch="tools"]');
            return Boolean(sec && !sec.querySelector('.load-err') && sec.textContent.includes('[v3] Cookbook 样本'));
        }""")
        self.assertEqual(sec.locator('.feed-row').count(), 1)
        # 503 仅产生一次预期的资源加载 console.error；排除该预期 503 日志后不得有 JS 异常
        self.assertEqual([e for e in errors if '503' not in e], [])

    def test_cdn_mismatch_is_still_rejected_and_capped_without_loop(self):
        """红队：meta.json 未变但 CDN 吐出错版分组页，必须拒绝错版且自动检查仅 1 次；同步后点「再试一次」恢复。"""
        meta_calls = []
        serve_bad_oss = {'active': True}

        def handler(route, url, state):
            if url.path.endswith('/data/meta.json'):
                meta_calls.append(url.query)
                return False
            if url.path.endswith('/data/channel/tools/g-oss-tools/page-1.json') and serve_bad_oss['active']:
                payload = json.loads((state['site'] / 'data/channel/tools/g-oss-tools/page-1.json').read_text())
                payload['publication_id'] = 'mismatched-cdn-pub'
                route.fulfill(json=payload)
                return True
            return False

        page, errors, _ = self._open(1440, 900, handler=handler)
        self._click_channel(page, '工具与项目')
        page.locator('#chGroupBar button[data-ch-group="oss-tools"]').click()
        sec = page.locator('.ch-sec[data-ch="tools"]')
        sec.locator('.load-err [data-retry="tools"][data-retry-group="oss-tools"]').wait_for(state='visible')
        self.assertEqual(sec.locator('.feed-row').count(), 0)
        # 首次 boot 1 次 + 自动恢复检查最多 1 次 = 2 次，绝不死循环
        self.assertEqual(len(meta_calls), 2)

        # CDN 追平版本后点击「再试一次」即可加载成功
        serve_bad_oss['active'] = False
        sec.locator('.load-err [data-retry="tools"][data-retry-group="oss-tools"]').click()
        page.wait_for_function("""() => {
            const sec = document.querySelector('.ch-sec[data-ch="tools"]');
            return Boolean(sec && !sec.querySelector('.load-err') && sec.querySelectorAll('.feed-row').length === 2);
        }""")
        self.assertIn('[v1] 开源工具样本 A', sec.inner_text())
        self.assertEqual(errors, [])

    def test_channel_page2_sentinel_recovers_after_new_build(self):
        """其他频道（如时事）滑到底触发 page-2 懒加载时若已跨版本，同样自动恢复不卡死。"""
        page, errors, state = self._open(1440, 900)
        sec = page.locator('.ch-sec[data-ch="current"]')
        self.assertEqual(sec.locator('.feed-row').count(), 30)
        state['site'] = self.site_v2
        page.evaluate("""() => {
            const root = document.querySelector('#channelRoot');
            root.scrollTop = root.scrollHeight;
        }""")
        page.wait_for_function("""() => {
            const sec = document.querySelector('.ch-sec[data-ch="current"]');
            return Boolean(sec && !sec.querySelector('.load-err') && sec.textContent.includes('[v2] 时事新闻第 1 条'));
        }""")
        self.assertEqual(errors, [])

    def test_boot_retry_preserves_ch_group_bar(self):
        """冷启动首次失败后点「重试」，不得丢失 #chGroupBar。"""
        fail_boot = {'active': True}

        def handler(route, url, _state):
            if url.path.endswith('/data/meta.json') and fail_boot['active']:
                route.fulfill(status=503, body='offline')
                return True
            return False

        page, errors, _ = self._open(1440, 900, handler=handler)
        page.locator('[data-boot-retry]').wait_for(state='visible')
        fail_boot['active'] = False
        page.locator('[data-boot-retry]').click()
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.wait_for(state='visible')
        self._click_channel(page, '工具与项目')
        page.locator('#chGroupBar:not([hidden])').wait_for(state='visible')
        page.locator('#chGroupBar button[data-ch-group="official-blog"]').click()
        page.wait_for_function("""() => document.querySelectorAll('.ch-sec[data-ch="tools"] .feed-row').length === 2""")
        self.assertEqual([e for e in errors if '503' not in e], [])

    def test_grid4_strict_50_50_column_widths_desktop_and_mobile(self):
        """核验 .sg-grid-4 在桌面三栏（含 300px 窄中栏）与手机 390×844 下左右列严格 50/50（差值 ≤1px）且零裁切。"""
        cases = (
            (1440, 900, False, None),
            (1440, 900, False, 300),
            (390, 844, True, None),
        )
        for width, height, touch, mid_px in cases:
            with self.subTest(viewport=f'{width}x{height}', mid_px=mid_px):
                page, errors, _ = self._open(width, height, touch=touch)
                if mid_px is not None:
                    page.evaluate(f"document.documentElement.style.setProperty('--wb-mid-w', '{mid_px}px')")
                self._click_channel(page, '科技与 AI')
                page.wait_for_timeout(200)
                geom = page.evaluate("""() => {
                    const root = document.querySelector('#channelRoot');
                    const grid = document.querySelector('.ch-sec[data-ch="tech-ai"] .sg-grid-4');
                    if (!root || !grid) return null;
                    const rr = root.getBoundingClientRect();
                    const gr = grid.getBoundingClientRect();
                    const cards = [...grid.querySelectorAll('.feed-row.is-grid-card')].map((card) => {
                        const cr = card.getBoundingClientRect();
                        const h3 = card.querySelector('h3');
                        const meta = card.querySelector('.f-meta');
                        return {
                            w: cr.width,
                            left: cr.left,
                            right: cr.right,
                            overflowX: card.scrollWidth > card.clientWidth + 1,
                            h3Overflow: Boolean(h3 && h3.scrollWidth > h3.clientWidth + 1),
                            metaOverflow: Boolean(meta && meta.scrollWidth > meta.clientWidth + 1),
                        };
                    });
                    return {
                        rootOverflow: root.scrollWidth > root.clientWidth + 1,
                        rootRight: rr.right,
                        gridLeft: gr.left,
                        gridRight: gr.right,
                        cards,
                    };
                }""")
                self.assertIsNotNone(geom)
                self.assertFalse(geom['rootOverflow'], f'存在横向溢出: {geom}')
                self.assertEqual(len(geom['cards']), 4)
                left_col = geom['cards'][0]
                right_col = geom['cards'][1]
                self.assertLessEqual(abs(left_col['w'] - right_col['w']), 1.0, f'左右列不等宽: {geom["cards"]}')
                self.assertLessEqual(abs(geom['cards'][2]['w'] - geom['cards'][3]['w']), 1.0, f'第二行左右列不等宽: {geom["cards"]}')
                for idx, card in enumerate(geom['cards']):
                    self.assertLessEqual(card['right'], geom['gridRight'] + 1.0, f'card[{idx}] 超出 grid 右边界: {card}')
                    self.assertLessEqual(card['right'], geom['rootRight'] + 1.0, f'card[{idx}] 超出 root 右边界: {card}')
                    self.assertFalse(card['overflowX'], f'card[{idx}] 横向裁切: {card}')
                    self.assertFalse(card['h3Overflow'], f'card[{idx}] 标题横向裁切: {card}')
                    self.assertFalse(card['metaOverflow'], f'card[{idx}] 元信息横向裁切: {card}')
                self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
