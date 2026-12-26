"""Wave-1A（构建端 _search_entry word_count/稀疏 duration_ms + 浏览器端 我有 5 分钟 / 关注单）完整单测。

100% 合成数据、零联网、零修改已跟踪文件、绝不触碰 tg.db / .env / 生产目录。
"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

from rebang.archive.build import _search_entry
from rebang.site import builder
from tests.rebang_site_testdata import envelope, hotsearch, news

NOW = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)


def _make_post(
    platform: str,
    handle: str,
    name: str,
    idx: int,
    published_at: datetime,
    *,
    title: str = '',
    summary: str = '',
    body: str = '',
    blocks: list | None = None,
    media: list | None = None,
) -> dict:
    sid = handle if platform == 'telegram' else f'{platform}-{handle}'
    item = {
        'id': f'{sid}:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': sid,
        'source_name': name,
        'title': title,
        'summary': summary,
        'body': body,
        'url': f'https://example.test/{platform}/{handle}/{idx}',
        'published_at': published_at.isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
        'blogger': {
            'platform': platform,
            'handle': handle,
            'display_name': name,
            'avatar': None,
            'media': media or [],
            'quote': None,
        },
    }
    if blocks is not None:
        item['blocks'] = blocks
    return item


class SearchEntryWordCountAndDurationTests(unittest.TestCase):
    def test_non_video_word_count_matches_lib_reading_stats_and_dedupes_leading_title(self):
        # blocks 优先于 body/summary，且首段重复标题与【标题】去重
        item_blocks = {
            'id': 'cna-world:b1',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'cna-world',
            'source_name': 'CNA',
            'title': '核心标题',
            'summary': '短摘要',
            'body': '旧正文不应被重复统计',
            'blocks': [
                {'type': 'p', 'text': '核心标题\n第一段正文内容'},
                {'type': 'ul', 'items': ['列表甲', '列表乙']},
                {'type': 'img', 'url': 'https://img.test/a.jpg', 'alt': '图片说明不算字数'},
            ],
            'published_at': '2026-12-25T10:00:00+08:00',
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
        }
        entry = _search_entry(item_blocks)
        # '核心标题'(4) + '第一段正文内容'(7) + '列表甲'(3) + '列表乙'(3) = 17
        self.assertEqual(entry['word_count'], 17)
        self.assertNotIn('duration_ms', entry)

        # 【标题】去重
        item_bracket = {
            'id': 'cna-world:b2',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'cna-world',
            'source_name': 'CNA',
            'title': '快讯标题',
            'summary': '【快讯标题】补充说明文字',
            'body': '',
            'published_at': '2026-12-25T10:00:00+08:00',
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
        }
        # '快讯标题'(4) + '补充说明文字'(6) = 10
        self.assertEqual(_search_entry(item_bracket)['word_count'], 10)

        # 纯标题无正文/无摘要 -> 0（不硬估）
        item_empty = {
            'id': 'cna-world:b3',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'cna-world',
            'source_name': 'CNA',
            'title': '只有标题没有正文',
            'summary': '',
            'body': '',
            'published_at': '2026-12-25T10:00:00+08:00',
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
        }
        self.assertEqual(_search_entry(item_empty)['word_count'], 0)

    def test_video_post_word_count_zero_and_sparse_duration_ms(self):
        yt_with_dur = _make_post(
            'youtube', 'karpathy', 'Karpathy', 1, NOW,
            title='深度视频讲解',
            summary='这里即使有简介文字视频帖字数也应记 0',
            media=[{'type': 'youtube', 'url': 'https://youtu.be/abc', 'duration_ms': 185000}],
        )
        e_dur = _search_entry(yt_with_dur)
        self.assertEqual(e_dur['word_count'], 0)
        self.assertEqual(e_dur['duration_ms'], 185000)

        yt_no_dur = _make_post(
            'youtube', 'karpathy', 'Karpathy', 2, NOW,
            title='无时长视频',
            summary='没有时长字段',
            media=[{'type': 'youtube', 'url': 'https://youtu.be/def'}],
        )
        e_nodur = _search_entry(yt_no_dur)
        self.assertEqual(e_nodur['word_count'], 0)
        self.assertNotIn('duration_ms', e_nodur)

        yt_zero_dur = _make_post(
            'youtube', 'karpathy', 'Karpathy', 3, NOW,
            title='零时长视频',
            media=[{'type': 'youtube', 'url': 'https://youtu.be/ghi', 'duration_ms': 0}],
        )
        self.assertNotIn('duration_ms', _search_entry(yt_zero_dur))

        # 非视频帖即便媒体有误填 duration_ms 也不应写出 duration_ms
        non_video = _make_post(
            'x', 'dotey', '宝玉', 1, NOW,
            summary='图文帖子正文',
            media=[{'type': 'photo', 'url': 'https://img.test/1.jpg', 'duration_ms': 9999}],
        )
        e_nv = _search_entry(non_video)
        self.assertGreater(e_nv['word_count'], 0)
        self.assertNotIn('duration_ms', e_nv)

    def test_zero_english_original_leak_and_body_pending_counts_only_chinese_translation(self):
        raw_en_translated = {
            'id': 'bbc-world:en1',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC',
            'title': 'SECRET ENGLISH HEADLINE SHOULD NEVER LEAK',
            'summary': 'SECRET ENGLISH SUMMARY SHOULD NEVER LEAK',
            'body': 'SECRET ENGLISH BODY ' * 200,
            'published_at': '2026-12-25T10:00:00Z',
            'lang': 'en',
            'translated': True,
            'translation': {
                'title': '中文译文标题',
                'summary': '中文译文摘要内容',
                'body_pending': True,
            },
        }
        entry = _search_entry(raw_en_translated)
        blob = json.dumps(entry, ensure_ascii=False)
        self.assertNotIn('SECRET ENGLISH', blob)
        self.assertEqual(entry['original_title'], '')
        self.assertEqual(entry['original_summary'], '')
        # 只计 '中文译文标题'(6) + '中文译文摘要内容'(8) = 14，不计 4000 字英文正文
        self.assertEqual(entry['word_count'], 14)

        raw_en_untranslated = {
            'id': 'bbc-world:en2',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC',
            'title': 'Untranslated English Story',
            'summary': 'Untranslated English summary prose here.',
            'body': 'Long untranslated English article body prose.',
            'published_at': '2026-12-25T10:00:00Z',
            'lang': 'en',
            'translated': False,
        }
        self.assertEqual(_search_entry(raw_en_untranslated)['word_count'], 0)


def _wave1a_site_items() -> list[dict]:
    items: list[dict] = []
    # 多频道深度/快讯样本（含 K3.2 跨侧实体触发 #artCrossMentions）
    items.append(
        news(
            'cna-world', 'current', 101,
            title='时事深度报道：K3.2 基准评测发布',
            summary='关于 K3.2 架构与性能的时事深度解读。',
            body='关于 K3.2 架构与性能的时事深度解读。' + '这是一段用于凑足约两分钟阅读字数的中文合成报道正文内容。' * 26,
            url='https://news.example.test/current/101',
            source_name='CNA International',
        ) | {'published_at': (NOW - timedelta(minutes=5)).isoformat()}
    )
    items.append(
        news(
            'mit-news-ai', 'tech-ai', 201,
            title='科技频道：Qwen3-32B 推理框架进展',
            summary='Qwen3-32B 在本地量化部署中吞吐提升。',
            body='Qwen3-32B 在本地量化部署中吞吐提升。' + '这是一段科技与人工智能频道的合成长文段落内容。' * 34,
            url='https://news.example.test/tech/201',
            source_name='MIT News AI',
        ) | {'published_at': (NOW - timedelta(minutes=12)).isoformat()}
    )
    items.append(
        news(
            'chattymoney', 'finance', 301,
            title='财经快讯：芯片供应链季度观察',
            summary='芯片供应链订单与库存周期保持稳健。',
            body='芯片供应链订单与库存周期保持稳健。' + '补充财经快讯事实与季度观察。' * 10,
            url='https://news.example.test/finance/301',
            source_name='ChattyMoney',
        ) | {'published_at': (NOW - timedelta(minutes=18)).isoformat()}
    )
    items.append(
        news(
            'apple-newsroom', 'digital', 401,
            title='数码快讯：新机能效与续航实测',
            summary='桌面与移动终端能效曲线小幅提升。',
            body='桌面与移动终端能效曲线小幅提升。' + '数码快讯正文补充信息。' * 8,
            url='https://news.example.test/digital/401',
            source_name='Apple Newsroom',
        ) | {'published_at': (NOW - timedelta(minutes=25)).isoformat()}
    )
    items.append(
        news(
            'selfhst', 'tools', 501,
            title='工具与项目：轻量本地阅读器更新',
            summary='新增快捷键与本地静态索引支持。',
            body='新增快捷键与本地静态索引支持。' + '工具与项目更新详情说明。' * 12,
            url='https://news.example.test/tools/501',
            source_name='selfh.st',
        ) | {'published_at': (NOW - timedelta(minutes=30)).isoformat()}
    )
    # 额外第二批候选用于测试「换一批」
    for idx in range(2, 7):
        items.append(
            news(
                'npr-world', 'current', 100 + idx,
                title=f'时事补充报道第 {idx} 篇：K3.2 生态动态',
                summary=f'第 {idx} 篇 K3.2 合成摘要内容。',
                body=f'第 {idx} 篇 K3.2 合成正文。' + '时事补充报道合成中文段落。' * 16,
                url=f'https://news.example.test/current/{100 + idx}',
                source_name='NPR World',
            ) | {'published_at': (NOW - timedelta(minutes=35 + idx * 5)).isoformat()}
        )

    # 博主侧样本：含 K3.2 跨侧提及 + X 短帖 + 带 duration_ms 的短 YouTube 视频
    items.append(
        _make_post(
            'x', 'karpathy', 'Andrej Karpathy', 1, NOW - timedelta(minutes=8),
            title='实测 K3.2 与 Qwen3-32B 推理表现',
            summary='今天实测了 K3.2 与 Qwen3-32B，推理延迟与显存占用都很克制。',
            body='今天实测了 K3.2 与 Qwen3-32B，推理延迟与显存占用都很克制。',
        )
    )
    items.append(
        _make_post(
            'youtube', 'UCXUPKJO5MZQN11PqgIvyuvQ', 'Andrej Karpathy', 2, NOW - timedelta(minutes=15),
            title='2 分钟速览 K3.2 架构变化',
            summary='简短技术演示视频。',
            media=[{'type': 'youtube', 'url': 'https://www.youtube.com/watch?v=demoWave1A', 'duration_ms': 125000}],
        )
    )
    return items


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class Wave1ABrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / 'in').mkdir()
        (root / 'in' / 'ingest.json').write_text(json.dumps(envelope(_wave1a_site_items())), encoding='utf-8')
        (root / 'in' / 'hotsearch.json').write_text(json.dumps(hotsearch()), encoding='utf-8')
        cls.out = root / 'site'
        builder.build(cls.out, root / 'in', now=NOW, hot_archive_dir=root / 'hot')
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def test_build_output_search_index_has_word_count_and_sparse_duration_without_touching_pages(self):
        idx = json.loads((self.out / 'data/search-index.json').read_text(encoding='utf-8'))
        by_id = {e['id']: e for e in idx['entries']}
        self.assertGreater(by_id['cna-world:101']['word_count'], 400)
        self.assertNotIn('duration_ms', by_id['cna-world:101'])
        yt = by_id['youtube-UCXUPKJO5MZQN11PqgIvyuvQ:2']
        self.assertEqual(yt['word_count'], 0)
        self.assertEqual(yt['duration_ms'], 125000)

        # 分页 JSON 不加 word_count / 顶层 duration_ms
        ch_page = json.loads((self.out / 'data/channel/current/page-1.json').read_text(encoding='utf-8'))
        for it in ch_page['items']:
            self.assertNotIn('word_count', it)
            self.assertNotIn('duration_ms', it)

    def _new_page(self, *, width: int, height: int, color_scheme: str = 'light'):
        is_mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            is_mobile=is_mobile,
            has_touch=is_mobile,
            color_scheme=color_scheme,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.clock.install(time=NOW)
        errors: list[str] = []
        requests_log: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, [], f'JS pageerror: {errors}'))

        def serve(route):
            url = urlsplit(route.request.url)
            requests_log.append(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'missing',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        page.route('**/*', serve)
        return page, requests_log

    def _open(self, page):
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.wait_for_timeout(150)

    def test_desktop_cold_start_five_min_pack_shuffle_return_and_watch_flow(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, reqs = self._new_page(width=1440, height=900, color_scheme=scheme)
                self._open(page)

                # 硬红线：首页冷启动与打开「简报」默认每日简报页，search-index.json 请求严格 === 0
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])
                self.assertEqual(page.locator('#sgBriefHost, #sgBriefBlock, #sgRoundBlock, #sgFiveMinBlock, #qwEmptySwitch, #qwDesktopHost, #readerGuideList').count(), 0)

                # 从桌面空态「前往简报」进入「简报」页（默认每日简报），仍严格 0 次请求 search-index.json
                page.locator('#btnGoBrief').click()
                page.locator('#view-brief.on #briefSubTabs [data-brief-tab="daily"].active').wait_for(state='visible')
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

                # 主动点开「我有 5 分钟」子视图后才按需懒加载 search-index.json
                page.locator('#briefSubTabs [data-brief-tab="five"]').click()
                page.locator('#briefFivePanel [data-qw-item-id]').first.wait_for(state='visible')
                self.assertEqual(len([u for u in reqs if 'search-index.json' in u]), 1)
                summary_text = page.locator('#briefFivePanel [data-qw-summary]').inner_text()
                self.assertIn('分钟', summary_text)

                first_batch_ids = page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all(
                    'els => els.map(e => e.dataset.qwItemId)'
                )
                self.assertGreaterEqual(len(first_batch_ids), 2)

                # 换一批
                page.locator('#briefFivePanel [data-qw-shuffle]').click()
                second_batch_ids = page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all(
                    'els => els.map(e => e.dataset.qwItemId)'
                )
                self.assertNotEqual(second_batch_ids, first_batch_ids)

                # 切 10 分钟预算并验证持久化 <64B 且不污染 sg_read_ids_v1
                page.locator('#briefFivePanel [data-qw-budget="10"]').click()
                pref_raw = page.evaluate("localStorage.getItem('sg_five_min_prefs_v1')")
                self.assertIsNotNone(pref_raw)
                self.assertLess(len(pref_raw.encode('utf-8')), 64)
                self.assertEqual(json.loads(pref_raw)['budget'], 10)
                self.assertIsNone(page.evaluate("localStorage.getItem('sg_read_ids_v1')"))

                # 点击条目直开详情并支持返回原队列
                queue_before = page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all(
                    'els => els.map(e => e.dataset.qwItemId)'
                )
                page.locator('#briefFivePanel [data-qw-item-id]').first.click()
                page.locator('#articleView.on').wait_for(state='visible')
                page.locator('#btnArtClose').click()
                page.locator('#view-brief.on #briefSubTabs [data-brief-tab="five"].active').wait_for(state='visible')
                page.locator('#briefFivePanel [data-qw-item-id]').first.wait_for(state='visible')
                queue_after = page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all(
                    'els => els.map(e => e.dataset.qwItemId)'
                )
                self.assertEqual(queue_after, queue_before, '返回后应保留原队列顺序')

                # 零横向溢出
                overflow = page.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
                self.assertLessEqual(overflow, 0)

    def test_mobile_portrait_and_landscape_five_min_cold_start_and_no_regression(self):
        # 1. 手机竖屏 390×844：频道首页零堆叠、冷启动与默认简报页 search-index.json === 0、切「我有 5 分钟」按需懒加载并可进入详情返回
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, reqs = self._new_page(width=390, height=844, color_scheme=scheme)
                self._open(page)

                self.assertEqual(page.locator('.tabbar button').count(), 5)
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])
                self.assertEqual(page.locator('#sgBriefHost, #sgBriefBlock, #sgRoundBlock, #sgFiveMinBlock').count(), 0)

                # 进入「简报」页（默认每日简报）：仍严格 0 次请求 search-index.json
                page.locator('.tabbar [data-view="brief"]').click()
                page.locator('#view-brief.on #briefSubTabs [data-brief-tab="daily"].active').wait_for(state='visible')
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

                # 切「我有 5 分钟」后按需懒加载 search-index.json
                page.locator('#briefSubTabs [data-brief-tab="five"]').click()
                page.locator('#briefFivePanel [data-qw-item-id]').first.wait_for(state='visible')
                self.assertEqual(len([u for u in reqs if 'search-index.json' in u]), 1)

                # 点击进入详情再返回，顺滑停留在「我有 5 分钟」队列
                page.locator('#briefFivePanel [data-qw-item-id]').first.click()
                page.locator('#articleView.on').wait_for(state='visible')
                page.locator('#btnBack').click()
                page.locator('#view-brief.on #briefSubTabs [data-brief-tab="five"].active').wait_for(state='visible')
                page.locator('#briefFivePanel [data-qw-item-id]').first.wait_for(state='visible')

                overflow = page.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
                self.assertLessEqual(overflow, 0)

        # 2. 手机横屏 844×390（max-height<=520px）：频道首页零堆叠且冷启动 search-index.json === 0，通过抽屉进简报仍支持按需切换
        page_land, reqs_land = self._new_page(width=844, height=390, color_scheme='dark')
        self._open(page_land)
        self.assertEqual([u for u in reqs_land if 'search-index.json' in u], [])
        self.assertEqual(page_land.locator('#sgBriefHost, #sgFiveMinBlock, #qwEmptySwitch').count(), 0)
        page_land.locator('#btnExpandNav').click()
        page_land.locator('.desk-nav [data-desk-view="brief"]').click()
        page_land.locator('#view-brief.on #briefSubTabs [data-brief-tab="daily"].active').wait_for(state='visible')
        self.assertEqual([u for u in reqs_land if 'search-index.json' in u], [])
        page_land.locator('#briefSubTabs [data-brief-tab="five"]').click()
        page_land.locator('#briefFivePanel [data-qw-item-id]').first.wait_for(state='visible')
        self.assertEqual(len([u for u in reqs_land if 'search-index.json' in u]), 1)
        self.assertLessEqual(page_land.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth'), 0)

    def test_watch_list_search_add_new_count_advance_delete_and_cm_tok_follow(self):
        page, reqs = self._new_page(width=390, height=844, color_scheme='dark')
        # 预置 1 条旧 seen_at 的关注主题验证「新增 N 条」与点击推进 seen_at
        seeded_watch = {
            'v': 1,
            'items': [
                {
                    'id': '|k3.2',
                    'q': 'K3.2',
                    'created_at': (NOW - timedelta(hours=2)).isoformat(),
                    'seen_at': (NOW - timedelta(minutes=20)).isoformat(),
                    'seen_ids': [],
                },
            ],
        }
        page.add_init_script(
            f"localStorage.setItem('sg_watch_topics_v1', {json.dumps(json.dumps(seeded_watch))})"
        )
        self._open(page)
        # 冷启动未开搜索依然 0 请求 search-index.json
        self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

        # 打开搜索面板：空态在「最近看过」上方展示「关注单」并显示新增条数
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-watch-section]').wait_for(state='visible')
        page.wait_for_function("""() => {
          const b = document.querySelector('[data-watch-row="|k3.2"] [data-watch-new]');
          return b && Number(b.getAttribute('data-watch-new-count')) >= 2;
        }""")
        order_ok = page.evaluate("""() => {
          const w = document.querySelector('[data-watch-section]');
          const r = document.querySelector('[data-recent-section], [data-recent-empty]');
          return Boolean(w && r && (w.compareDocumentPosition(r) & Node.DOCUMENT_POSITION_FOLLOWING));
        }""")
        self.assertTrue(order_ok, '关注单必须在最近看过上方')

        # 点击关注项进入查看并推进 seen_at，绝不污染 sg_read_ids_v1
        page.locator('[data-watch-open="|k3.2"]').click()
        page.locator('[data-search-hit]').first.wait_for(state='visible')
        self.assertEqual(page.locator('[data-search-input]').input_value(), 'K3.2')
        self.assertIsNone(page.evaluate("localStorage.getItem('sg_read_ids_v1')"))

        # 清空搜索词回到空态：K3.2 新增数已推进归 0
        page.locator('[data-search-input]').fill('')
        page.locator('[data-watch-row="|k3.2"]').wait_for(state='visible')
        self.assertEqual(
            page.locator('[data-watch-row="|k3.2"] [data-watch-new]').get_attribute('data-watch-new-count'),
            '0',
        )

        # 搜索新词 -> 点击「+ 追后续」加入关注单
        page.locator('[data-search-input]').fill('芯片')
        page.locator('[data-search-watch]').wait_for(state='visible')
        self.assertEqual(page.locator('[data-search-watch]').inner_text().strip(), '+ 追后续')
        # 390px 下筛选条 + 追后续按钮零横向溢出
        bar_overflow = page.evaluate("""() => {
          const bar = document.querySelector('[data-search-filters]');
          return bar.scrollWidth - bar.clientWidth;
        }""")
        self.assertLessEqual(bar_overflow, 0)
        page.locator('[data-search-watch]').click()
        self.assertEqual(page.locator('[data-search-watch]').inner_text().strip(), '已关注')

        # 清空搜索回空态：新主题在关注单中，删除之
        page.locator('[data-search-input]').fill('')
        page.locator('[data-watch-row="|芯片"]').wait_for(state='visible')
        page.locator('[data-watch-del="|芯片"]').click()
        self.assertEqual(page.locator('[data-watch-row="|芯片"]').count(), 0)
        page.locator('[data-search-close]').click()

        # 详情底部 cm-tok 实体标签顺手加关注
        page.locator('[data-id="cna-world:101"]').first.click()
        page.locator('#articleView.on #artCrossMentions:not([hidden]) [data-watch-token]').first.wait_for(state='visible')
        # 找一个尚未关注的 token（或测试 K3.2 切换）
        tok_btn = page.locator('#artCrossMentions [data-watch-token="K3.2"]')
        self.assertEqual(tok_btn.get_attribute('aria-pressed'), 'true')
        tok_btn.click()
        self.assertEqual(page.locator('#artCrossMentions [data-watch-token="K3.2"]').get_attribute('aria-pressed'), 'false')
        page.locator('#artCrossMentions [data-watch-token="K3.2"]').click()
        self.assertEqual(page.locator('#artCrossMentions [data-watch-token="K3.2"]').get_attribute('aria-pressed'), 'true')

    def test_legacy_search_index_without_word_count_degrades_honestly(self):
        page, _ = self._new_page(width=1440, height=900, color_scheme='light')
        raw_index = json.loads((self.out / 'data/search-index.json').read_text(encoding='utf-8'))
        legacy_index = dict(raw_index)
        legacy_index['entries'] = [
            {k: v for k, v in e.items() if k not in ('word_count', 'duration_ms')}
            for e in raw_index['entries']
        ]
        page.route('**/data/search-index.json*', lambda route: route.fulfill(json=legacy_index))
        self._open(page)
        page.locator('#btnGoBrief').click()
        page.locator('#briefSubTabs [data-brief-tab="five"]').click()
        page.locator('#briefFivePanel [data-qw-degraded]').wait_for(state='visible')
        self.assertIn('不估算耗时', page.locator('#briefFivePanel [data-qw-degraded]').inner_text())


if __name__ == '__main__':
    unittest.main()
