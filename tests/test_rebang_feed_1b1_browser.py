"""拾光资讯信息流改版 1B-1 离线浏览器端到端回归测试。

覆盖核心场景：
1. 微博纯转发（本地原帖头像 + 4 图原帖九宫格 + 灯箱翻页 + 不重复原帖正文 + 不出重复 thumb）；
2. 微博带评转发（博主评论在前、原帖在后、缺原帖头像降级首字圆标、详情提供「打开原帖 ›」）；
3. 阿欢裁定：带评转发英文原帖未译完态（展示博主中文评论 + 引用位「原帖翻译中」+「打开原帖 ›」、公网 DOM 零英文外露）；
4. 三态闸门「纯转发 + 👍 + 缩略图」正常展示非空卡片；
5. 即刻（jike）旧卡零回归；
6. 1280×800 / 669×840 / 956×440 / 390×844 四视口深浅双模单列无横向溢出。
"""
from __future__ import annotations

import io
import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from PIL import Image

from rebang.bloggers import media as media_mod
from rebang.site import builder as site

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=BEIJING)


def _png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (320, 320)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return buf.getvalue()


def _build_feed_1b1_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    mdir = root / 'media'

    colors = {
        'outer-av': (63, 108, 153),
        'q-av': (201, 122, 9),
        'q-img-1': (45, 92, 138),
        'q-img-2': (72, 122, 168),
        'q-img-3': (108, 160, 208),
        'q-img-4': (168, 120, 56),
        'emoji-thumb': (52, 168, 120),
    }

    def fake_get(url: str) -> bytes:
        for key, color in colors.items():
            if key in url:
                return _png_bytes(color, (64, 64) if 'av' in key else (480, 360))
        raise RuntimeError('403')

    posts = [
        {
            'id': 'weibo-1560906700:pure-fwd',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1560906700',
            'source_name': '阑夕',
            'title': '',
            'summary': '',
            'body': '',
            'url': 'https://weibo.com/1560906700/PureFwd1',
            'published_at': (NOW - timedelta(minutes=15)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': '1560906700',
                'display_name': '阑夕',
                'avatar': 'https://tva1.sinaimg.cn/outer-av.jpg',
                'media': [],
                'metrics': {'reply': 14, 'repost': 68, 'like': 520},
                'quote': {
                    'kind': 'forward',
                    'handle': '1708877153',
                    'display_name': '都市报道',
                    'avatar': 'https://tvax3.sinaimg.cn/q-av.jpg',
                    'published_at': (NOW - timedelta(hours=2)).isoformat(),
                    'url': 'https://weibo.com/1708877153/OrigPure1',
                    'text': '这是完整补抓后的纯转发原帖长文正文，带四张本地化高清配图与原帖作者头像，卡片顶部应标「转发」且绝不重复输出。',
                    'media': [
                        {'type': 'image', 'url': f'https://wx1.sinaimg.cn/large/q-img-{i}.jpg'}
                        for i in range(1, 5)
                    ],
                },
            },
        },
        {
            'id': 'weibo-1560906700:comment-repost',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1560906700',
            'source_name': '阑夕',
            'title': '',
            'summary': '这是博主的中文点评，应当清晰呈现在原帖引用卡上方。',
            'body': '这是博主的中文点评，应当清晰呈现在原帖引用卡上方。',
            'url': 'https://weibo.com/1560906700/CommentRep1',
            'published_at': (NOW - timedelta(minutes=30)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': '1560906700',
                'display_name': '阑夕',
                'avatar': 'https://tva1.sinaimg.cn/outer-av.jpg',
                'media': [],
                'metrics': {'reply': 8, 'repost': 19, 'like': 140},
                'quote': {
                    'handle': '22220001',
                    'display_name': '工程日志',
                    'avatar': 'https://tvax3.sinaimg.cn/missing-403-av.jpg',
                    'published_at': (NOW - timedelta(hours=3)).isoformat(),
                    'url': 'https://weibo.com/22220001/OrigComment1',
                    'text': '这是原帖头像下载失败后降级首字圆标的中文原帖正文，详情页应展示「打开原帖 ›」入口。',
                },
            },
        },
        {
            'id': 'weibo-1560906700:pending-en',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1560906700',
            'source_name': '阑夕',
            'title': '',
            'summary': '这条英文原帖很有意思，先发中文点评，原帖译好后会自动补齐。',
            'body': '这条英文原帖很有意思，先发中文点评，原帖译好后会自动补齐。',
            'url': 'https://weibo.com/1560906700/PendingEn1',
            'published_at': (NOW - timedelta(minutes=45)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': '1560906700',
                'display_name': '阑夕',
                'avatar': 'https://tva1.sinaimg.cn/outer-av.jpg',
                'media': [],
                'quote': {
                    'handle': '90001',
                    'display_name': '原帖作者',
                    'published_at': (NOW - timedelta(hours=4)).isoformat(),
                    'url': 'https://weibo.com/90001/origEn',
                    'text': 'UNTRANSLATED_ENGLISH_MUST_NOT_LEAK We released a new inference architecture today.',
                },
            },
        },
        {
            'id': 'weibo-1560906700:emoji-fwd',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1560906700',
            'source_name': '阑夕',
            'title': '',
            'summary': '',
            'body': '',
            'url': 'https://weibo.com/1560906700/EmojiFwd1',
            'published_at': (NOW - timedelta(hours=1)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': '1560906700',
                'display_name': '阑夕',
                'avatar': 'https://tva1.sinaimg.cn/outer-av.jpg',
                'media': [],
                'quote': {
                    'kind': 'forward',
                    'handle': '33330001',
                    'display_name': '视觉笔记',
                    'published_at': (NOW - timedelta(hours=5)).isoformat(),
                    'url': 'https://weibo.com/33330001/OrigEmoji1',
                    'text': '👍',
                    'media': [{'type': 'image', 'url': 'https://wx1.sinaimg.cn/large/emoji-thumb.jpg'}],
                },
            },
        },
        {
            'id': 'jike-C0052298-F57E-483F-9BBA-0C6BF17AB59E:legacy-jike',
            'kind': 'post',
            'channel': None,
            'source_id': 'jike-C0052298-F57E-483F-9BBA-0C6BF17AB59E',
            'source_name': '即刻博主',
            'title': '',
            'summary': '即刻旧卡转发评论零回归。',
            'body': '即刻旧卡转发评论零回归。',
            'url': 'https://m.okjike.com/reposts/1',
            'published_at': (NOW - timedelta(hours=2)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'jike',
                'handle': 'C0052298-F57E-483F-9BBA-0C6BF17AB59E',
                'display_name': '即刻博主',
                'media': [],
                'quote': {
                    'handle': 'legacy-uuid',
                    'display_name': '造App',
                    'text': '旧版即刻引用原帖正文，确认 1B-1 后仍正常渲染。',
                    'url': 'https://m.okjike.com/users/legacy-uuid',
                },
            },
        },
    ]

    media_mod.localize_weibo(posts, mdir, get=fake_get)
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': posts,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': [],
    }, ensure_ascii=False), encoding='utf-8')

    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class Feed1B1BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = _build_feed_1b1_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open_blogger_view(self, width: int, height: int, *, color_scheme: str = 'light'):
        ctx = self.browser.new_context(viewport={'width': width, 'height': height}, color_scheme=color_scheme)
        page = ctx.new_page()

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            if path.is_file():
                mime, _ = mimetypes.guess_type(str(path))
                return route.fulfill(status=200, body=path.read_bytes(), content_type=mime or 'application/octet-stream')
            return route.fulfill(status=404, body=b'missing')

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        btn = page.locator('.desk-nav [data-desk-view="blogger"]')
        if btn.is_visible():
            btn.click()
        elif page.locator('#btnExpandNav').is_visible():
            page.locator('#btnExpandNav').click()
            btn.wait_for(state='visible')
            btn.click()
        else:
            page.locator('.tabbar [data-view="blogger"]').click()
        page.wait_for_selector('#view-blogger.on #blRows > *')
        for toggle in page.locator('#blRows [data-streak-toggle][aria-expanded="false"]').all():
            toggle.click()
        page.wait_for_selector('#blRows article[data-id="weibo-1560906700:pure-fwd"]')
        return ctx, page

    def test_weibo_quote_cards_lightbox_pending_placeholder_and_jike_compat(self):
        ctx, page = self._open_blogger_view(1280, 800, color_scheme='dark')
        try:
            # 0. 全页 DOM 零未译英文外露
            full_dom_text = page.locator('#blRows').inner_text()
            self.assertNotIn('UNTRANSLATED_ENGLISH_MUST_NOT_LEAK', full_dom_text)
            self.assertNotIn('inference architecture', full_dom_text)

            # 1. 纯转发：标「转发」、原帖正文只出现一次、走本地头像、4 图九宫格接入灯箱且无重复 thumb
            fwd = page.locator('#blRows article[data-id="weibo-1560906700:pure-fwd"]')
            self.assertEqual(fwd.locator('.fwd-tag').inner_text().strip(), '转发')
            fwd_text = fwd.inner_text()
            self.assertEqual(fwd_text.count('这是完整补抓后的纯转发原帖长文正文'), 1)
            self.assertEqual(fwd.locator('.thumb').count(), 0)
            q_av = fwd.locator('.quote img.q-av')
            self.assertTrue((q_av.get_attribute('src') or '').startswith('media/weibo/'))
            self.assertEqual(fwd.locator('.quote .media-grid.n4 .cell').count(), 4)

            # 点击原帖图片打开全屏灯箱并支持翻页 + ESC
            fwd.locator('.quote .media-grid .cell').first.click()
            page.wait_for_selector('#zoomView.on')
            self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 4')
            page.keyboard.press('ArrowRight')
            self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 4')
            page.keyboard.press('Escape')
            page.wait_for_selector('#zoomView.on', state='detached')

            # 点「转发」进入详情页：完整展示、不重复原帖、显示「打开原帖 ›」
            fwd.locator('.fwd-tag a').click()
            page.wait_for_selector('#articleView.on')
            detail_text = page.locator('#articleBody').inner_text()
            self.assertEqual(detail_text.count('这是完整补抓后的纯转发原帖长文正文'), 1)
            open_orig = page.locator('#articleBody .quote a.q-open')
            self.assertEqual(open_orig.get_attribute('href'), 'https://weibo.com/1708877153/OrigPure1')
            self.assertIn('原帖 ↗', open_orig.inner_text())
            page.keyboard.press('Escape')
            page.wait_for_selector('#articleView.on', state='detached')

            # 2. 带评转发：博主评论在前、原帖在后、缺头像降级首字圆标
            comment_card = page.locator('#blRows article[data-id="weibo-1560906700:comment-repost"]')
            c_text = comment_card.inner_text()
            self.assertLess(c_text.index('这是博主的中文点评'), c_text.index('这是原帖头像下载失败'))
            self.assertEqual(comment_card.locator('.quote .q-av-letter').inner_text().strip(), '工')

            # 3. 带评转发英文原帖未译完：博主中文评论 + 「原帖翻译中」+ 原帖链接
            pending = page.locator('#blRows article[data-id="weibo-1560906700:pending-en"]')
            self.assertIn('这条英文原帖很有意思', pending.inner_text())
            self.assertIn('原帖翻译中', pending.locator('.quote.is-pending').inner_text())
            pending_link = pending.locator('.quote.is-pending a.q-open-inline')
            self.assertEqual(pending_link.get_attribute('href'), 'https://weibo.com/90001/origEn')

            # 4. 纯转发 + 👍 + 缩略图非空
            emoji_card = page.locator('#blRows article[data-id="weibo-1560906700:emoji-fwd"]')
            self.assertEqual(emoji_card.locator('.fwd-tag').inner_text().strip(), '转发')
            self.assertIn('👍', emoji_card.locator('.quote .t-body').inner_text())
            self.assertEqual(emoji_card.locator('.quote .media-grid.n1 .cell').count(), 1)

            # 5. 即刻旧卡零回归
            jike = page.locator('#blRows article[data-id="jike-C0052298-F57E-483F-9BBA-0C6BF17AB59E:legacy-jike"]')
            self.assertIn('即刻旧卡转发评论零回归', jike.inner_text())
            self.assertIn('旧版即刻引用原帖正文', jike.inner_text())
            self.assertEqual(jike.locator('.quote .q-av-letter').inner_text().strip(), '造')
        finally:
            ctx.close()

    def test_four_viewports_dual_theme_single_column_no_overflow(self):
        for w, h in ((1280, 800), (669, 840), (956, 440), (390, 844)):
            for scheme in ('light', 'dark'):
                ctx, page = self._open_blogger_view(w, h, color_scheme=scheme)
                try:
                    scroll_w = page.evaluate('document.documentElement.scrollWidth')
                    self.assertLessEqual(scroll_w, w, f'{w}×{h} ({scheme}) 出现横向溢出: {scroll_w}')
                    boxes = page.evaluate("""() => Array.from(document.querySelectorAll('#blRows article.tweet')).map(el => {
                        const r = el.getBoundingClientRect();
                        return {id: el.dataset.id, left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width};
                    })""")
                    self.assertGreaterEqual(len(boxes), 5)
                    for i in range(1, len(boxes)):
                        self.assertGreaterEqual(boxes[i]['top'], boxes[i - 1]['bottom'] - 1)
                    for b in boxes:
                        self.assertLessEqual(b['width'], 425 if w >= 768 else w)
                finally:
                    ctx.close()


if __name__ == '__main__':
    unittest.main()
