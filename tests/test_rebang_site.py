"""frontend-v11：构建器单测（分页、banner 选图、本地图、来源状态、深链索引、功能挂载、归档调用）。不联网。"""
import hashlib
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from rebang.contract import schema
from rebang.site import builder as site
from tests.rebang_site_testdata import NOW, envelope, hotsearch, img, news, site_items

ROOT = Path(__file__).resolve().parents[1]


class SiteBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.inp = self.dir / 'in'
        self.inp.mkdir()
        # 不让单测去真的调 history 分支的归档（写仓库 var/），归档调用单独测
        patcher = mock.patch.object(site, '_run_archive', lambda items, out, report: report.update(archive='test-skip'))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, name, data):
        (self.inp / name).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def build(self, **kw):
        out = self.dir / 'site'
        kw.setdefault('hot_archive_dir', self.dir / 'hot-archive')  # 不写仓库 var/
        report = site.build(out, self.inp, now=NOW, **kw)
        return out, report

    def read(self, out, rel):
        return json.loads((out / 'data' / rel).read_text(encoding='utf-8'))

    def test_pagination_30_per_page_and_last_page_has_no_more(self):
        pages = site.paginate(list(range(65)))
        self.assertEqual([len(p['items']) for p in pages], [30, 30, 5])
        self.assertEqual([p['has_more'] for p in pages], [True, True, False])
        self.assertEqual({p['pages'] for p in pages}, {3})
        empty = site.paginate([])
        self.assertEqual(len(empty), 1)
        self.assertEqual(empty[0]['items'], [])
        self.assertFalse(empty[0]['has_more'])

    def test_banner_picks_at_most_five_good_unique_recent_images(self):
        items = [news('tnews365', 'current', n, minutes=n, image=img(n)) for n in range(7)]
        items[1]['image'] = img(0)                     # 同图不重复
        items[2]['image'] = img(2, 200, 100)           # 短边 < 240
        items[3]['image'] = img(3, 3000, 1000)         # 比例 3.0 > 2.4
        items[4]['image'] = {'url': 'https://img.test/nodim.png'}  # 宽高未知不进 banner
        picked = site.select_banners(items)
        self.assertEqual([i['id'] for i in picked], ['tnews365:0', 'tnews365:5', 'tnews365:6'])
        many = [news('tnews365', 'current', n, minutes=n, image=img(n)) for n in range(9)]
        self.assertEqual(len(site.select_banners(many)), 5)
        old = [news('tnews365', 'current', 0, image=None), news('tnews365', 'current', 1, minutes=60 * 40, image=img(1))]
        self.assertEqual(site.select_banners(old), [], '超出「当天最新」窗口的旧图不进 banner')

    def test_fixture_fallback_when_input_dir_empty(self):
        out, report = self.build()
        self.assertTrue(report['fallback_fixture'])
        meta = self.read(out, 'meta.json')
        self.assertTrue(meta['fixture'])
        self.assertEqual([c['slug'] for c in meta['channels']], schema.channel_slugs())
        self.assertTrue((out / 'index.html').exists() and (out / 'app.js').exists() and (out / 'lib.js').exists())
        # 频道首页 A2：平台图标按配置的来源类型标；电报迁入博主后 telegram.svg 仍供博主页复用
        platforms = {k: v for c in meta['channels'] for k, v in c['source_platforms'].items()}
        config = {s['id']: s['type'] for c in schema.load_channels()['channels'] for s in c['sources']}
        self.assertEqual(platforms, config)
        self.assertNotIn('shuangyunews_rss', platforms)
        self.assertTrue((out / 'icons' / 'telegram.svg').exists() and (out / 'icons' / 'blog.svg').exists())

    def test_brand_icons_copied_and_head_tags_present(self):
        out, _ = self.build()
        html = (out / 'index.html').read_text(encoding='utf-8')
        self.assertIn('noindex,nofollow', html)
        self.assertIn('favicon-32x32.png', html)
        self.assertIn('apple-touch-icon.png', html)
        self.assertIn('manifest.webmanifest', html)
        self.assertIn('<title>拾光资讯</title>', html)
        self.assertIn('<meta property="og:site_name" content="拾光资讯">', html)
        self.assertIn('https://news.kwinweng.com/og-image.png', html)
        self.assertNotIn('class="brand-logo"', html)
        self.assertNotIn('src="logo.png"', html)
        for name in ('favicon.ico', 'favicon-16x16.png', 'favicon-32x32.png',
                     'favicon-dark-16x16.png', 'favicon-dark-32x32.png', 'apple-touch-icon.png',
                     'icon-192.png', 'icon-512.png', 'icon-192-maskable.png', 'icon-512-maskable.png',
                     'logo.png', 'og-image.png', 'manifest.webmanifest',
                     'apple-splash-1170x2532.png', 'apple-splash-1179x2556.png', 'apple-splash-1206x2622.png',
                     'apple-splash-1290x2796.png', 'apple-splash-1398x2034.png', 'apple-splash-1878x2670.png',
                     'apple-splash-1488x2266.png', 'apple-splash-2266x1488.png',
                     'apple-splash-dark-1170x2532.png', 'apple-splash-dark-1179x2556.png',
                     'apple-splash-dark-1206x2622.png', 'apple-splash-dark-1290x2796.png',
                     'apple-splash-dark-1398x2034.png', 'apple-splash-dark-1878x2670.png',
                     'apple-splash-dark-1488x2266.png', 'apple-splash-dark-2266x1488.png'):
            self.assertTrue((out / name).is_file(), name)
        # 头部每个图标/启动图/清单链接（去掉 ?v= 缓存版本号）都指向构建产物里真实存在的文件
        import re
        hrefs = re.findall(r'<link rel="(?:icon|apple-touch-icon|manifest|apple-touch-startup-image)"[^>]*href="([^"]+)"', html)
        self.assertGreaterEqual(len(hrefs), 23)
        for href in hrefs:
            self.assertTrue((out / href.split('?', 1)[0]).is_file(), href)
        self.assertIn('apple-touch-icon.png?v=', html)
        self.assertEqual(html.count('apple-touch-startup-image'), 16)
        from PIL import Image
        self.assertEqual(Image.open(out / 'favicon-32x32.png').size, (32, 32))
        self.assertEqual(Image.open(out / 'favicon-dark-32x32.png').size, (32, 32))
        self.assertEqual(Image.open(out / 'apple-splash-1206x2622.png').size, (1206, 2622))
        self.assertEqual(Image.open(out / 'apple-splash-1488x2266.png').size, (1488, 2266))
        self.assertEqual(Image.open(out / 'apple-splash-1398x2034.png').size, (1398, 2034))
        self.assertEqual(Image.open(out / 'apple-splash-1878x2670.png').size, (1878, 2670))
        self.assertEqual(Image.open(out / 'apple-splash-dark-1290x2796.png').size, (1290, 2796))
        self.assertEqual(Image.open(out / 'apple-touch-icon.png').size, (180, 180))
        self.assertEqual(Image.open(out / 'icon-192.png').size, (192, 192))
        self.assertEqual(Image.open(out / 'icon-512.png').size, (512, 512))
        self.assertEqual(Image.open(out / 'og-image.png').size, (1200, 630))
        manifest = json.loads((out / 'manifest.webmanifest').read_text(encoding='utf-8'))
        self.assertEqual(manifest['name'], '拾光资讯')
        self.assertEqual(manifest['short_name'], '拾光资讯')
        purposes = {(icon['src'], icon['purpose']) for icon in manifest['icons']}
        self.assertEqual(purposes, {('icon-192.png', 'any'), ('icon-512.png', 'any'),
                                    ('icon-192-maskable.png', 'maskable'), ('icon-512-maskable.png', 'maskable')})

    def test_full_build_pages_banner_feed_hotsearch_and_id_index(self):
        self.write('ingest.json', envelope(site_items()))
        self.write('hotsearch.json', hotsearch())
        out, report = self.build(public_base='https://news.example/')
        meta = self.read(out, 'meta.json')
        self.assertEqual(meta['public_base'], 'https://news.example/')
        current = meta['channels'][0]
        self.assertEqual((current['slug'], len(current['banner']), current['feed_total'], current['pages']), ('current', 5, 66, 3))
        page1 = self.read(out, 'channel/current/page-1.json')
        self.assertLessEqual(sum(1 for it in page1['items'] if it['source_id'] == 'cna-world'), 6)
        page3 = self.read(out, 'channel/current/page-3.json')
        self.assertEqual((len(page3['items']), page3['has_more']), (29, False))
        banner_ids = {i['id'] for i in current['banner']}
        feed_ids = {i['id'] for n in (1, 2, 3) for i in self.read(out, f'channel/current/page-{n}.json')['items']}
        self.assertFalse(banner_ids & feed_ids, 'banner 条目不在信息流里重复')
        self.assertEqual(self.read(out, 'channel/finance/page-1.json')['total'], 3)
        index = self.read(out, 'id-index.json')
        self.assertEqual(index['cna-world:69'], 'channel/current/page-3.json')
        self.assertEqual(index['cna-world:0'], 'meta.json')
        self.assertEqual(index['tnews365:8'], 'blogger/telegram/all/page-1.json')
        self.assertEqual(index['x-dotey:0'], 'blogger/x/all/page-1.json')
        self.assertNotIn('bloggers.json', set(index.values()))
        hot = self.read(out, 'hotsearch.json')
        self.assertEqual([p['status'] for p in hot['providers']], ['ok', 'error', 'empty'])
        bloggers = self.read(out, 'bloggers.json')
        tg = next(p for p in bloggers['platforms'] if p['id'] == 'telegram')
        self.assertTrue(tg['connected'])
        self.assertEqual(tg['icon'], 'icons/telegram.svg')
        self.assertEqual(tg['name'], '电报')
        x = next(p for p in bloggers['platforms'] if p['id'] == 'x')
        self.assertTrue(x['connected'])
        self.assertFalse(next(p for p in bloggers['platforms'] if p['id'] == 'weibo')['connected'])

    def test_invalid_items_dropped_and_duplicates_merged(self):
        good = news('cna-world', 'current', 1)
        dup_url = news('cna-world', 'current', 2, url=good['url'])
        wrong_channel = news('cna-world', 'bogus', 3)
        hl = news('hot-daily', 'current', 4, url=good['url'], highlight=True, highlight_date='2026-11-15')
        self.write('ingest.json', envelope([good, dup_url, wrong_channel, hl, dict(good)]))
        out, report = self.build()
        entry = next(f for f in report['files'] if f['file'] == 'ingest.json')
        self.assertEqual(entry['dropped'], 1)
        items = self.read(out, 'channel/current/page-1.json')['items']
        # 同来源同链接、标题不同：频道内合并只认「同链接且原标题相同、不同来源」，两条都留
        self.assertEqual(sorted(i['id'] for i in items), ['cna-world:1', 'cna-world:2'])
        self.assertFalse(any('highlight' in i for i in items), '旧重点整理稿不能给原条目打标')
        self.assertNotIn('hot-daily:4', self.read(out, 'id-index.json'))

    def test_invalid_hotsearch_becomes_error_not_fake_ranks(self):
        self.write('ingest.json', envelope([news('tnews365', 'current', 1)]))
        bad = hotsearch()
        bad['providers'][1]['items'] = [{'rank': 1, 'title': 'x', 'url': 'https://a.b/', 'pinned': False}]
        self.write('hotsearch.json', bad)
        out, report = self.build()
        hot = self.read(out, 'hotsearch.json')
        self.assertTrue(report['hotsearch']['errors'])
        self.assertEqual({p['id']: p['status'] for p in hot['providers']},
                         {'baidu': 'ok', 'zhihu': 'error', 'bilibili': 'empty'})
        self.assertEqual(hot['providers'][1]['items'], [])

    def test_local_images_copied_into_site_media(self):
        pic = self.dir / 'media' / 'cna-world' / '1_1.webp'
        pic.parent.mkdir(parents=True)
        pic.write_bytes(b'RIFFfakewebp')
        a = news('cna-world', 'current', 1)
        a['image_local'] = {'path': str(pic), 'rel': 'media/cna-world/1_1.webp', 'width': 1200, 'height': 700}
        b = news('cna-world', 'current', 2, minutes=1)
        b['image_local'] = {'path': str(self.dir / 'missing.webp'), 'rel': 'media/x.webp', 'width': 1200, 'height': 700}
        c = news('cna-world', 'current', 3, minutes=2, image=img(3))
        c['image_local'] = {'path': str(pic), 'rel': 'media/cna-world/1_1.webp', 'width': 1, 'height': 1}
        d = news('cna-world', 'current', 4, minutes=3)
        d['image_local'] = {'path': str(pic), 'rel': '../../etc/passwd', 'width': 1, 'height': 1}
        self.write('ingest.json', envelope([a, b, c, d]))
        out, report = self.build()
        self.assertEqual(report['media_copied'], 1)
        self.assertEqual(report['files'][0]['dropped'], 1, '契约拒收带 .. 的 image_local.rel')
        self.assertEqual((out / 'media/cna-world/1_1.webp').read_bytes(), b'RIFFfakewebp')
        meta = self.read(out, 'meta.json')
        banner = {i['id']: i for i in meta['channels'][0]['banner']}
        self.assertEqual(banner['cna-world:1']['image'], {'url': 'media/cna-world/1_1.webp', 'width': 1200, 'height': 700})
        self.assertEqual(banner['cna-world:3']['image']['url'], 'https://img.test/3.png', '已有网络图不被本地图覆盖')
        feed = self.read(out, 'channel/current/page-1.json')['items']
        self.assertIsNone(next(i for i in feed if i['id'] == 'cna-world:2')['image'], '本地文件不在就当无图')
        self.assertFalse(any('image_local' in i for i in feed))

    def test_source_status_marks_unavailable_sources_per_channel(self):
        env = envelope([news('tnews365', 'current', 1)])
        env['sources'] = [{'id': 'tnews365', 'name': '竹新社', 'channel': 'current', 'status': 'ok'},
                          {'id': 'bbc-world', 'name': 'BBC World', 'channel': 'current', 'status': 'error', 'error': 'http_500'},
                          {'id': 'hot-daily', 'name': '今日重点', 'channel': None, 'status': 'error'}]
        self.write('ingest.json', env)
        out, _ = self.build()
        meta = {c['slug']: c for c in self.read(out, 'meta.json')['channels']}
        self.assertNotIn('world', meta)
        self.assertEqual([s['name'] for s in meta['current']['unavailable']], ['BBC World'])

    def test_legacy_world_channel_input_is_read_as_current_20261128(self):
        # 环球并入时事：合并前生成的旧输入（channel=world）不能被丢，也不能让来源异常提示消失
        old = news('bbc-world', 'world', 7)
        env = envelope([old])
        env['sources'] = [{'id': 'bbc-world', 'name': 'BBC World', 'channel': 'world', 'status': 'error', 'error': 'http_500'}]
        self.write('ingest.json', env)
        out, report = self.build()
        entry = next(f for f in report['files'] if f['file'] == 'ingest.json')
        self.assertEqual(entry['dropped'], 0)
        self.assertIn('bbc-world:7', self.read(out, 'id-index.json'))
        self.assertIn('bbc-world:7', {i['id'] for i in self.read(out, 'channel/current/page-1.json')['items']})
        self.assertFalse((out / 'data' / 'channel' / 'world').exists())
        meta = {c['slug']: c for c in self.read(out, 'meta.json')['channels']}
        self.assertEqual([s['name'] for s in meta['current']['unavailable']], ['BBC World'])

    def test_malformed_channel_value_is_dropped_not_fatal_20261128(self):
        bad_list, bad_dict = news('cna-world', 'current', 8), news('cna-world', 'current', 9)
        bad_list['channel'], bad_dict['channel'] = [], {}
        good = news('cna-world', 'current', 10)
        self.write('ingest.json', envelope([bad_list, bad_dict, good]))
        out, report = self.build()
        entry = next(f for f in report['files'] if f['file'] == 'ingest.json')
        self.assertEqual(entry['dropped'], 2)
        self.assertIn('cna-world:10', self.read(out, 'id-index.json'))

    def test_old_digest_kept_when_same_url_feed_item_is_not_publishable_20261128(self):
        # 合并前：中文整理稿在时事、同链接未译好的 BBC 在环球，各自独立。合并后不能两篇都丢。
        url = 'https://www.bbc.co.uk/news/articles/merge-gate'
        digest = news('hot-daily', 'current', 5, url=url, title='中文整理稿', summary='中文摘要。', body='中文正文。')
        bbc = news('bbc-world', 'world', 6, url=url, lang='en', title='English headline', summary='English summary',
                   body='English body')
        self.write('ingest.json', envelope([digest, bbc]))
        out, _ = self.build()
        self.assertIn('hot-daily:5', self.read(out, 'id-index.json'))

    def test_source_status_uses_latest_row_per_source_20261128(self):
        old = envelope([news('tnews365', 'current', 1)])
        old['generated_at'] = '2026-11-15T10:00:00+08:00'
        old['sources'] = [{'id': 'bbc-world', 'name': 'BBC World', 'channel': 'world', 'status': 'error',
                           'fetched_at': '2026-11-15T10:00:00+08:00'}]
        new = envelope([news('tnews365', 'current', 2)])
        new['sources'] = [{'id': 'bbc-world', 'name': 'BBC World', 'channel': 'current', 'status': 'ok',
                           'fetched_at': '2026-11-15T11:00:00+08:00'}]
        self.write('a-old.json', old)
        self.write('b-new.json', new)
        out, _ = self.build()
        meta = {c['slug']: c for c in self.read(out, 'meta.json')['channels']}
        self.assertEqual(meta['current']['unavailable'], [], '较新的状态是正常，不再提示取不到')
        new['sources'][0]['status'] = 'error'
        self.write('b-new.json', new)
        out, _ = self.build()
        meta = {c['slug']: c for c in self.read(out, 'meta.json')['channels']}
        self.assertEqual([s['name'] for s in meta['current']['unavailable']], ['BBC World'], '同一来源只提示一次')

    def test_malformed_source_status_row_is_skipped_not_fatal_20261128(self):
        env = envelope([news('tnews365', 'current', 1)])
        env['sources'] = [{'id': ['bbc-world'], 'channel': 'world', 'status': 'ok'},
                          {'id': {'x': 1}, 'channel': 'current', 'status': 'error', 'name': '坏行'}]
        self.write('ingest.json', env)
        out, _ = self.build()
        self.assertIn('tnews365:1', self.read(out, 'id-index.json'))

    def test_health_uses_latest_status_per_source_20261128(self):
        # 较新的 current/ok 先读入、较旧的 world/error 后读入：健康页不能按读入顺序把旧故障盖上去
        new = envelope([news('tnews365', 'current', 1)])
        new['sources'] = [{'id': 'bbc-world', 'name': 'BBC World', 'channel': 'current', 'status': 'ok', 'count': 3,
                           'fetched_at': '2026-11-15T11:00:00+08:00'}]
        old = envelope([news('tnews365', 'current', 2)])
        old['sources'] = [{'id': 'bbc-world', 'name': 'BBC World', 'channel': 'world', 'status': 'error',
                           'error': 'http_500', 'fetched_at': '2026-11-15T10:00:00+08:00'}]
        self.write('a-new.json', new)
        self.write('b-old.json', old)
        out, _ = self.build()
        meta = {c['slug']: c for c in self.read(out, 'meta.json')['channels']}
        self.assertEqual(meta['current']['unavailable'], [])
        row = next(r for r in self.read(out, 'health.json')['sources'] if r['id'] == 'bbc-world')
        self.assertNotIn(row['status'], ('failed', 'error'), row)

    def test_source_health_uses_batch_time_when_fetch_times_match(self):
        old = envelope([news('bbc-world', 'world', 1)])
        old['generated_at'] = '2026-11-15T09:00:00Z'
        old['sources'] = [{'id': 'bbc-world', 'channel': 'world', 'status': 'error',
                           'fetched_at': '2026-11-15T16:00:00+08:00'}]
        new = envelope([])
        new['generated_at'] = '2026-11-15T18:00:00+08:00'
        new['sources'] = [{'id': 'bbc-world', 'channel': 'current', 'status': 'ok',
                           'fetched_at': '2026-11-15T08:00:00Z'}]
        for first, second in ((old, new), (new, old)):
            with self.subTest(first=first['generated_at']):
                self.write('a.json', first)
                self.write('z.json', second)
                out, _ = self.build()
                current = self.read(out, 'meta.json')['channels'][0]
                self.assertEqual(current['unavailable'], [])
                health = {r['id']: r['status'] for r in self.read(out, 'health.json')['sources']}
                self.assertEqual(health['bbc-world'], 'ok')

    def test_source_batch_exact_time_tie_uses_filename_not_input_order(self):
        older_name = ('a.json', {**envelope([]), 'sources': [{'id': 'bbc-world', 'status': 'ok'}]})
        later_name = ('z.json', {**envelope([]), 'sources': [{'id': 'bbc-world', 'status': 'error'}]})
        for inputs in ((older_name, later_name), (later_name, older_name)):
            with self.subTest(first=inputs[0][0]):
                unavailable = site.source_status(inputs)['current']
                self.assertEqual([r['id'] for r in unavailable], ['bbc-world'])

    def test_new_source_failure_without_channel_uses_config_and_hides_raw_error(self):
        old = envelope([news('bbc-world', 'world', 1)])
        old['generated_at'] = '2026-11-15T17:00:00+08:00'
        old['sources'] = [{'id': 'bbc-world', 'channel': 'world', 'name': 'BBC World', 'status': 'ok'}]
        new = envelope([])
        new['generated_at'] = '2026-11-15T18:00:00+08:00'
        new['sources'] = [{'id': 'bbc-world', 'name': 'BBC World', 'status': 'error',
                           'error': 'synthetic-private-error-marker'}]
        for first, second in ((old, new), (new, old)):
            with self.subTest(first=first['generated_at']):
                self.write('a.json', first)
                self.write('z.json', second)
                out, _ = self.build()
                meta = self.read(out, 'meta.json')
                current = next(c for c in meta['channels'] if c['slug'] == 'current')
                self.assertEqual([s['id'] for s in current['unavailable']], ['bbc-world'])
                self.assertTrue(all(not c['unavailable'] for c in meta['channels'] if c is not current))
                health = self.read(out, 'health.json')
                row = next(r for r in health['sources'] if r['id'] == 'bbc-world')
                self.assertEqual((row['group'], row['status']), ('时事', 'failed'))
                self.assertNotIn('synthetic-private-error-marker', json.dumps([meta, health]))

    def test_bad_source_status_cannot_replace_valid_status(self):
        for valid in ('ok', 'error'):
            row = {'id': 'bbc-world', 'status': valid, 'fetched_at': NOW.isoformat()}
            good = {**envelope([news('bbc-world', 'current', 1)]), 'sources': [row]}
            good['generated_at'] = '2026-11-15T18:00:00+08:00'
            invalid = ({}, {'status': None}, {'status': ''}, {'status': '  '}, {'status': {}})
            for fields in invalid:
                bad = {**envelope([]), 'sources': [{'id': row['id'], 'fetched_at': row['fetched_at'], **fields}]}
                for first, second in ((good, bad), (bad, good)):
                    with self.subTest(valid=valid, fields=fields, first=first['generated_at']):
                        self.write('a.json', first)
                        self.write('z.json', second)
                        out, _ = self.build()
                        current = self.read(out, 'meta.json')['channels'][0]
                        health = {r['id']: r['status'] for r in self.read(out, 'health.json')['sources']}
                        self.assertEqual(health['bbc-world'], 'ok' if valid == 'ok' else 'failed')
                        self.assertEqual([r['id'] for r in current['unavailable']],
                                         [] if valid == 'ok' else ['bbc-world'])

    def test_conflicting_source_rows_in_same_batch_keep_failure_without_order_evidence(self):
        row = {'id': 'bbc-world', 'fetched_at': NOW.isoformat()}
        rows = [{**row, 'status': 'ok'}, {**row, 'status': 'error'}]
        env = envelope([news('bbc-world', 'current', 1)])
        for order in (rows, list(reversed(rows))):
            with self.subTest(first=order[0]['status']):
                self.write('input.json', {**env, 'sources': order})
                out, _ = self.build()
                current = self.read(out, 'meta.json')['channels'][0]
                self.assertEqual([r['id'] for r in current['unavailable']], ['bbc-world'])
                health = {r['id']: r['status'] for r in self.read(out, 'health.json')['sources']}
                self.assertEqual(health['bbc-world'], 'failed')

    def test_telegram_failure_and_recovery_agree_in_both_public_outputs(self):
        fetch = {'id': 'tnews365', 'fetched_at': '2026-11-15T16:00:00+08:00'}
        items = [news('tnews365', 'current', 1)]
        recovered = {**fetch, 'channel': 'current', 'status': 'ok', 'collection_ok': True}
        failures = [
            {**fetch, 'status': status, 'collection_ok': False} for status in ('ok', 'empty')
        ] + [{**fetch, 'status': 'ok', 'error': 'synthetic-private-telegram-marker'}]
        for failed in failures:
            for rows in ([failed, recovered], [recovered, failed]):
                # 0/1: respective row is newer; None: no batch time distinguishes them.
                for newer in (0, 1, None):
                    with self.subTest(failed=failed, first=rows[0], newer=newer):
                        first, second = (rows, []) if newer is None else ([rows[0]], [rows[1]])
                        for index, (name, batch) in enumerate(zip(('a.json', 'z.json'), (first, second))):
                            env = envelope(items if index == 0 else [])
                            env['generated_at'] = f'2026-11-15T{19 if index == newer else 18}:00:00+08:00'
                            self.write(name, {**env, 'sources': batch})
                        out, _ = self.build()
                        meta, health, bloggers = self.read(out, 'meta.json'), self.read(out, 'health.json'), self.read(out, 'bloggers.json')
                        tg_health = next(r for r in health['sources'] if r['id'] == 'telegram')
                        row = next(a for a in tg_health['accounts'] if a['id'] == 'tnews365')
                        failing = newer is None or rows[newer] is failed
                        self.assertEqual(row['status'], 'failed' if failing else 'ok')
                        tg_plat = next(p for p in bloggers['platforms'] if p['id'] == 'telegram')
                        acc = next(a for a in tg_plat['accounts'] if a['handle'] == 'tnews365')
                        self.assertEqual(acc['status'], 'error' if failing else 'ok')
                        current = next(c for c in meta['channels'] if c['slug'] == 'current')
                        self.assertEqual(current['unavailable'], [])
                        self.assertNotIn('synthetic-private-telegram-marker', json.dumps([meta, health, bloggers]))

    def test_empty_source_ids_stay_separate_with_damaged_rows(self):
        rows = [
            {'id': '', 'name': '合成来源甲', 'channel': 'world', 'status': 'error'},
            {'id': '', 'name': '合成来源乙', 'channel': 'current', 'status': 'error'},
            {'id': '  ', 'name': '合成来源丙', 'channel': 'current', 'status': 'error'},
            {'id': {'bad': True}, 'name': [], 'channel': 'current', 'status': 'error'},
            {'id': 'bbc-world', 'channel': ['current'], 'status': {'bad': True}},
            {'id': 'guardian-world', 'name': '停用来源', 'status': 'error'},
            None,
        ]
        env = envelope([news('bbc-world', 'current', 1)])
        for order in (rows, list(reversed(rows))):
            env['sources'] = order
            self.write('input.json', env)
            out, _ = self.build()
            current = self.read(out, 'meta.json')['channels'][0]
            self.assertCountEqual([s['name'] for s in current['unavailable']], ['合成来源甲', '合成来源乙', '合成来源丙'])
            self.assertIn('bbc-world:1', self.read(out, 'id-index.json'))

    @staticmethod
    def asset_url(out, name):
        digest = hashlib.sha256((out / name).read_bytes()).hexdigest()[:12]
        return f'{name}?v={digest}'

    def test_static_asset_urls_match_published_bytes_and_change_independently(self):
        web = self.dir / 'web'
        shutil.copytree(site.WEB_DIR, web)
        (web / 'features').mkdir(exist_ok=True)
        (web / 'features' / 'version-probe.js').write_bytes(b'// synthetic feature\r\n')
        external = '<script src="https://example.test/app.js?v=external" defer></script>'
        template_path = web / 'index.html'
        template = template_path.read_text(encoding='utf-8').replace('</body>', external + '\n</body>')
        template_path.write_text(template, encoding='utf-8')
        self.write('input.json', envelope([news('tnews365', 'current', 1)]))

        out, _ = self.build(web_dir=web)
        html = (out / 'index.html').read_text(encoding='utf-8')
        urls = {name: self.asset_url(out, name) for name in ('app.css', 'lib.js', 'health.js', 'app.js')}
        expected = template.replace('href="app.css"', f'href="{urls["app.css"]}"')
        for name in ('lib.js', 'health.js', 'app.js'):
            expected = expected.replace(f'src="{name}"', f'src="{urls[name]}"')
        features = sorted(path.name for path in (out / 'features').glob('*.js'))
        tags = '\n'.join(f'<script src="{self.asset_url(out, f"features/{name}")}"></script>' for name in features)
        self.assertEqual(html, expected.replace('<!--FEATURES-->', tags))

        out, _ = self.build(web_dir=web)
        self.assertEqual((out / 'index.html').read_text(encoding='utf-8'), html)

        app = web / 'app.js'
        app.write_bytes(app.read_bytes() + b'\n// synthetic change\n')
        out, _ = self.build(web_dir=web)
        new_url = self.asset_url(out, 'app.js')
        self.assertNotEqual(new_url, urls['app.js'])
        self.assertEqual((out / 'index.html').read_text(encoding='utf-8'),
                         html.replace(f'src="{urls["app.js"]}"', f'src="{new_url}"'))

    def test_missing_referenced_asset_leaves_previous_build_intact(self):
        web = self.dir / 'web'
        web.mkdir()
        (web / 'index.html').write_text('<script src="app.js"></script>', encoding='utf-8')
        out, _ = self.build()
        previous = (out / 'index.html').read_bytes()
        with self.assertRaisesRegex(FileNotFoundError, 'app[.]js'):
            self.build(web_dir=web)
        self.assertEqual((out / 'index.html').read_bytes(), previous)

    def test_feature_scripts_injected_only_when_present(self):
        web = self.dir / 'web'
        (web / 'features').mkdir(parents=True)
        (web / 'index.html').write_text('<body><!--FEATURES--></body>', encoding='utf-8')
        out, _ = self.build(web_dir=web)
        self.assertEqual((out / 'index.html').read_text(), '<body></body>')
        (web / 'features' / 'search.js').write_text('', encoding='utf-8')
        (web / 'features' / 'history.js').write_text('', encoding='utf-8')
        (web / 'features' / 'not-a-file.js').mkdir()
        out, _ = self.build(web_dir=web)
        history = self.asset_url(out, 'features/history.js')
        search = self.asset_url(out, 'features/search.js')
        self.assertEqual((out / 'index.html').read_text(),
                         f'<body><script src="{history}"></script>\n<script src="{search}"></script></body>')

    def test_refuses_to_overwrite_foreign_directory(self):
        out = self.dir / 'site'
        out.mkdir()
        (out / 'keep.txt').write_text('x')
        with self.assertRaises(SystemExit):
            site.build(out, self.inp, now=NOW)
        self.assertTrue((out / 'keep.txt').exists())


class ArchiveHookTests(unittest.TestCase):
    def test_calls_rebang_archive_build_when_available_and_skips_otherwise(self):
        calls = []
        fake = types.ModuleType('rebang.archive')
        fake.build = lambda items, out_dir, *, summarize_history: calls.append(
            (len(items), Path(out_dir), summarize_history))
        report = {}
        with mock.patch.dict(sys.modules, {'rebang.archive': fake}):
            site._run_archive([{'id': 'a'}], Path('/tmp/x'), report)
        self.assertEqual((report['archive'], calls), ('ok', [(1, Path('/tmp/x'), False)]))
        report = {}
        with mock.patch.dict(sys.modules, {'rebang.archive': None}):
            site._run_archive([], Path('/tmp/x'), report)
        self.assertTrue(report['archive'].startswith('skipped'))


@unittest.skipUnless((ROOT / 'var' / 'rebang' / 'in' / 'ingest.json').exists(), '本 worktree 没有真实 var/rebang/in')
class RealInputBuildTests(unittest.TestCase):
    def test_real_inputs_build(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(site, '_run_archive', lambda items, out, report: None):
            report = site.build(Path(tmp) / 'site', site.DEFAULT_IN, hot_archive_dir=Path(tmp) / 'hot')
        self.assertFalse(report['fallback_fixture'])
        self.assertGreater(report['news'], 0)


if __name__ == '__main__':
    unittest.main()


class RevisionBuildTests(unittest.TestCase):
    """热搜按日归档、博主分页、频道不嵌热搜。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.inp = self.dir / 'in'
        self.inp.mkdir()
        patcher = mock.patch.object(site, '_run_archive', lambda items, out, report: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, platform, handle, name, n, **extra):
        item = {'id': f'{handle}:{n}', 'kind': 'post', 'channel': None, 'source_id': handle, 'source_name': name,
                'title': f'标题{n}', 'summary': '摘要', 'url': '', 'lang': 'zh',
                'published_at': f'2026-11-15T{10 + n // 60:02d}:{n % 60:02d}:00+08:00',
                'blogger': {'platform': platform, 'handle': handle, 'display_name': name, 'media': []}}
        item.update(extra)
        return item

    def test_blogger_preview_pages_exclude_removed_platform(self):
        posts = [self.post('x', 'dotey', '宝玉', n) for n in range(45)] + [self.post('x', 'simonw', 'Simon Willison', 1)]
        posts.append(self.post('grok', 'world', '环球要闻', 1))  # 仍在磁盘上的旧输入不能进入新站
        (self.inp / 'ingest.json').write_text(json.dumps(envelope([news('tnews365', 'current', 1)] + posts)), encoding='utf-8')
        (self.inp / 'hotsearch.json').write_text(json.dumps(hotsearch()), encoding='utf-8')
        out = self.dir / 'site'
        site.build(out, self.inp, now=NOW, hot_archive_dir=self.dir / 'hot')
        data = out / 'data'
        bl = json.loads((data / 'bloggers.json').read_text(encoding='utf-8'))
        self.assertFalse(any(p['id'] == 'grok' for p in bl['platforms']))
        self.assertFalse((data / 'blogger/grok').exists())
        self.assertFalse((out / 'icons/grok.svg').exists())
        x = next(p for p in bl['platforms'] if p['id'] == 'x')
        self.assertEqual((x['name'], x['count'], x['icon']), ('X', 46, 'icons/x.svg'))
        dotey = next(a for a in x['accounts'] if a['handle'] == 'dotey')
        self.assertEqual((dotey['total'], dotey['key']), (45, site.blogger_key('dotey')))
        self.assertLessEqual(sum(1 for i in bl['items'] if i['blogger']['handle'] == 'dotey'), site.BLOGGER_PREVIEW)
        p1 = json.loads((data / 'blogger/x' / dotey['key'] / 'page-1.json').read_text(encoding='utf-8'))
        p2 = json.loads((data / 'blogger/x' / dotey['key'] / 'page-2.json').read_text(encoding='utf-8'))
        self.assertEqual((len(p1['items']), p1['has_more'], len(p2['items']), p2['has_more']), (30, True, 15, False))
        allp = json.loads((data / 'blogger/x/all/page-2.json').read_text(encoding='utf-8'))
        built = json.loads((data / 'meta.json').read_text(encoding='utf-8'))['built_at']
        self.assertEqual({p1['built_at'], p2['built_at'], allp['built_at']}, {built}, '博主分页带本次发布的 built_at')
        self.assertEqual(allp['total'], 46)
        idx = json.loads((data / 'id-index.json').read_text(encoding='utf-8'))
        self.assertNotIn('world:1', idx)
        self.assertEqual(idx['dotey:0'], 'blogger/x/all/page-2.json', '不在预览里的帖子深链也能找到')
        meta = json.loads((data / 'meta.json').read_text(encoding='utf-8'))
        self.assertFalse(any('hotsearch' in c for c in meta['channels']))

    def test_blogger_snapshot_identity_and_exact_feed_order(self):
        # 同一时钟重建：条数、ID、顺序均不变，只修改一条正文，索引和分页也必须能区分两版。
        rows = [self.post('x', 'dotey', '测试', 1, published_at='2026-11-15T10:00:00.000001+08:00'),
                self.post('weibo', 'sample', '测试', 2, published_at='2026-11-15T02:00:00.000002Z'),
                self.post('x', 'dotey', '测试', 3, published_at='2026-11-15T02:00:00.000001Z')]
        out = self.dir / 'site'

        def snapshot():
            (self.inp / 'ingest.json').write_text(json.dumps(envelope(rows)), encoding='utf-8')
            site.build(out, self.inp, now=NOW, hot_archive_dir=self.dir / 'hot', web_dir=None)
            data = out / 'data'
            read = lambda p: json.loads(p.read_text(encoding='utf-8'))
            meta, index = (read(data / name) for name in ('meta.json', 'bloggers.json'))
            expected = {'sample:2': 0, 'dotey:1': 1, 'dotey:3': 2}
            self.assertEqual(index['items'], [])
            paged_items = {}
            for plat_id in ('x', 'weibo'):
                for row in read(data / f'blogger/{plat_id}/all/page-1.json')['items']:
                    paged_items[row['id']] = row.get('feed_order')
            self.assertEqual(paged_items, expected)
            rev = meta.get('blogger_revision')
            self.assertTrue(rev)
            for doc in [index, *(read(p) for p in (data / 'blogger').rglob('page-*.json'))]:
                self.assertEqual((doc.get('built_at'), doc.get('blogger_revision')), (meta['built_at'], rev))
                self.assertTrue(all(r['feed_order'] == expected[r['id']] for r in doc['items']))
            return rev

        before = snapshot()
        rows.reverse()
        self.assertEqual(snapshot(), before, '相同内容和时间不因输入次序而换版')
        rows[0]['body'] = '这一条在同一秒重新构建时有修订。'
        self.assertNotEqual(snapshot(), before)

    def test_hotsearch_archive_written_per_day(self):
        (self.inp / 'ingest.json').write_text(json.dumps(envelope([news('tnews365', 'current', 1)])), encoding='utf-8')
        hot_dir = self.dir / 'hot'
        hot_dir.mkdir()
        old = hotsearch()
        old['generated_at'] = '2026-11-14T22:00:00+08:00'
        (hot_dir / '2026-11-14.json').write_text(json.dumps(old), encoding='utf-8')
        (self.inp / 'hotsearch.json').write_text(json.dumps(hotsearch()), encoding='utf-8')
        out = self.dir / 'site'
        report = site.build(out, self.inp, now=NOW, hot_archive_dir=hot_dir)
        index = json.loads((out / 'data/hotsearch/index.json').read_text(encoding='utf-8'))
        dates = [d['date'] for d in index['dates']]
        self.assertIn('2026-11-14', dates)
        self.assertEqual(report['hotsearch_archive']['days'], dates)
        day = json.loads((out / 'data/hotsearch/2026-11-14.json').read_text(encoding='utf-8'))
        self.assertEqual((day['date'], day['generated_at']), ('2026-11-14', '2026-11-14T22:00:00+08:00'))
