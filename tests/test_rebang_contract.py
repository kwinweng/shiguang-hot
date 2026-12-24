"""数据契约自检（集成分支 feat/rebang-v1 所有）。"""
import copy
import json
import unittest
from pathlib import Path

from rebang.contract import (channel_slugs, load_bloggers, load_channels, load_hotsearch, source_channel,
                             validate_hotsearch, validate_item, validate_items_envelope)

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests/fixtures/rebang/contract'


def fixture(name):
    return json.loads((FIX / name).read_text(encoding='utf-8'))


class ChannelConfigTests(unittest.TestCase):
    def test_five_channels_in_confirmed_order(self):
        self.assertEqual(channel_slugs(), ['current', 'finance', 'tech-ai', 'digital', 'tools'])
        names = [c['name'] for c in sorted(load_channels()['channels'], key=lambda c: c['order'])]
        self.assertEqual(names, ['时事', '财经', '科技与 AI', '数码', '工具与项目'])

    def test_each_source_in_exactly_one_channel(self):
        ids = [s['id'] for c in load_channels()['channels'] for s in c['sources']]
        self.assertEqual(len(ids), len(set(ids)))

    def test_nineteen_telegram_channels_migrated_to_bloggers_and_known_to_ingest(self):
        # 2026-12-07 阿欢拍板（item 92）：原 18 个 TG 频道 + reorx_share 共 19 个全部迁入博主「电报」，不再留在主题频道
        channel_tg = [s['id'] for c in load_channels()['channels'] for s in c['sources'] if s['type'] == 'telegram']
        self.assertEqual(channel_tg, [])
        tg_plat = next(p for p in load_bloggers()['platforms'] if p['id'] == 'telegram')
        self.assertEqual(tg_plat['name'], '电报')
        tg = [a['handle'] for a in tg_plat['accounts']]
        self.assertEqual(len(tg), 11)
        self.assertEqual(len(tg), len(set(tg)))
        existing = {s['id'] for s in json.loads((ROOT / 'sources.json').read_text(encoding='utf-8'))['sources']
                    if s['type'] == 'telegram'}
        self.assertFalse(set(tg) - existing, '新 TG 源必须先在 sources.json 存在')
        self.assertIn('reorx_share', tg)

    def test_inbox_sources_exist(self):
        existing = {s['id'] for s in json.loads((ROOT / 'sources.json').read_text(encoding='utf-8'))['sources']}
        inbox = [s['id'] for c in load_channels()['channels'] for s in c['sources'] if s['type'] == 'inbox']
        self.assertFalse(set(inbox) - existing)
        self.assertIn(load_channels()['highlights']['source_id'], existing)

    def test_no_channel_embeds_hotsearch_and_curated_inbox_left_channels(self):
        # 2026-11-15 21:26：热搜去底栏「热搜」页；推特爆款/环球要闻/GitHub 热门进博主页 Grok bot
        self.assertEqual([c['slug'] for c in load_channels()['channels'] if c.get('hotsearch')], [])
        self.assertEqual(load_hotsearch()['view'], 'hot')
        for sid in ('x', 'world', 'github', 'hot-daily'):
            self.assertIsNone(source_channel(sid))
        self.assertEqual(load_hotsearch()['max_items_per_provider'], 51)
        self.assertNotIn('尚未最终确认', load_hotsearch()['note'])

    def test_world_merged_into_current_20261128(self):
        # 2026-11-28：环球并入时事；2026-12-07 TG 全量迁入博主；2026-12-20 item:847 扩展时事精选源，原有 6 源顺序保留在前
        channels = {c['slug']: [s['id'] for s in c['sources']] for c in load_channels()['channels']}
        self.assertNotIn('world', channels)
        self.assertEqual(
            channels['current'],
            [
                'bbc-world', 'guardian-world', 'cna-world', 'france24-en', 'dw-world', 'npr-world',
                'the-conversation-global', 'propublica', 'bbc-zh', 'dw-zh', 'rest-of-world',
                'twreporter', 'bellingcat',
            ],
        )
        self.assertEqual(len(channels['current']), len(set(channels['current'])))
        for sid in ('bbc-world', 'guardian-world', 'cna-world', 'france24-en', 'dw-world', 'npr-world'):
            self.assertEqual(source_channel(sid), 'current')
        self.assertFalse(any(c['name'] == '环球' for c in load_channels()['channels']))
        self.assertIsNone(source_channel('freechinese'))
        self.assertIsNone(source_channel('shuangyunews_rss'))

    def test_apple_in_digital(self):
        self.assertEqual(source_channel('apple-newsroom'), 'digital')
        self.assertIsNone(source_channel('reorx_share'))


class HotsearchConfigTests(unittest.TestCase):
    def test_phase1_providers_no_weibo(self):
        ids = [p['id'] for p in load_hotsearch()['providers'] if p['enabled']]
        self.assertEqual(ids, ['baidu', 'zhihu', 'bilibili'])

    def test_fixture_valid(self):
        self.assertEqual(validate_hotsearch(fixture('hotsearch-valid.json')), [])

    def test_failed_provider_must_be_empty(self):
        bad = fixture('hotsearch-valid.json')
        bad['providers'][1]['items'] = copy.deepcopy(bad['providers'][0]['items'])
        self.assertTrue(validate_hotsearch(bad))

    def test_ok_needs_items(self):
        bad = fixture('hotsearch-valid.json')
        bad['providers'][0]['items'] = []
        self.assertTrue(validate_hotsearch(bad))


class BloggerConfigTests(unittest.TestCase):
    def test_counts(self):
        counts = {p['id']: len(p['accounts']) for p in load_bloggers()['platforms']}
        self.assertEqual(counts, {'telegram': 11, 'x': 66, 'blog': 23, 'jike': 13, 'weibo': 9, 'wechat': 10, 'youtube': 21})

    def test_pr851_d_roster_unique_and_dual_track_valid(self):
        cfg = load_bloggers()
        by_id = {p['id']: p for p in cfg['platforms']}
        self.assertEqual(sum(len(p['accounts']) for p in cfg['platforms']), 153)
        for p in cfg['platforms']:
            handles = [a['handle'].lower() for a in p['accounts']]
            self.assertEqual(len(handles), len(set(handles)), f'duplicate handle in {p["id"]}')
        wechat_by_handle = {a['handle']: a for a in by_id['wechat']['accounts']}
        public_feeds = {'MacTalk', '乱翻书', 'caoz的梦呓', '夕小瑶科技说', '王建硕', 'Founder Park', '晚点LatePost', '海外独角兽', '暗涌 Waves'}
        for handle in public_feeds:
            acct = wechat_by_handle[handle]
            self.assertEqual(acct.get('method'), 'wechat2rss-public-feed')
            self.assertIs(acct.get('login'), False)
            self.assertTrue(acct.get('feed', '').startswith('https://'))
        self.assertEqual(wechat_by_handle['独立开发变现周刊'].get('book_id'), 'MP_WXS_2399377006')
        self.assertNotIn('feed', wechat_by_handle['独立开发变现周刊'])
        weibo_handles = {a['handle'] for a in by_id['weibo']['accounts']}
        self.assertTrue({'6424794915', '1778375693', '1769173661'} <= weibo_handles)
        jike_handles = {a['handle'] for a in by_id['jike']['accounts']}
        self.assertTrue({
            '541e16ce-7faa-4476-ba8a-6b6c8971c75b',
            'E272054E-D904-4F13-A7EC-9ABD2CBF209E',
            'EE4FDFBB-C185-4D30-BB81-A0E90E814C26',
            '46CC5501-7267-4021-81CC-694FD6C69FB0',
        } <= jike_handles)
        blog_handles = {a['handle'] for a in by_id['blog']['accounts']}
        self.assertIn('phodal', blog_handles)


class ItemTests(unittest.TestCase):
    def test_news_body_status_contract_and_legacy_default(self):
        from rebang.contract import schema
        old = next(i for i in fixture('items-valid.json')['items'] if i['kind'] == 'news')
        self.assertNotIn('body_status', old)
        self.assertEqual(validate_item(old), [])
        for status in ('unknown', 'full', 'summary', 'quote', 'media'):
            with self.subTest(status=status):
                item = dict(old, body_status=status)
                self.assertEqual(validate_item(item), [])
                self.assertEqual(schema.news_body_status(item), status)
        self.assertEqual(schema.news_body_status(old), 'unknown')
        self.assertNotIn('body_status', old)

    def test_invalid_explicit_news_body_status_is_rejected_by_internal_schema(self):
        old = next(i for i in fixture('items-valid.json')['items'] if i['kind'] == 'news')
        for status in ('', 'FULL', 'other', None, True, 1, [], {}):
            with self.subTest(status=status):
                self.assertTrue(any('body_status' in e for e in validate_item(dict(old, body_status=status))))

    def test_fixture_valid(self):
        self.assertEqual(validate_items_envelope(fixture('items-valid.json')), [])

    def _item(self, index=0):
        return copy.deepcopy(fixture('items-valid.json')['items'][index])

    def test_source_cannot_move_channel(self):
        item = self._item()
        item['channel'] = 'finance'
        self.assertTrue(any('只能进' in e for e in validate_item(item)))

    def test_naive_time_rejected(self):
        item = self._item()
        item['published_at'] = '2026-11-15T19:00:00'
        self.assertTrue(validate_item(item))

    def test_translated_needs_label(self):
        item = self._item(1)
        item['translation']['label'] = ''
        self.assertTrue(validate_item(item))

    def test_chinese_not_translated(self):
        item = self._item()
        item.update(translated=True, translation={'title': 'a', 'summary': 'b', 'engine': 'e', 'label': '机器翻译'})
        self.assertTrue(validate_item(item))

    def test_post_has_no_channel_and_needs_blogger(self):
        item = self._item(3)
        item['channel'] = 'current'
        self.assertTrue(validate_item(item))
        item = self._item(3)
        del item['blogger']
        self.assertTrue(validate_item(item))

    def test_unknown_metric_rejected(self):
        item = self._item(3)
        item['blogger']['metrics']['fans'] = 1
        self.assertTrue(validate_item(item))

    def test_javascript_url_rejected(self):
        item = self._item()
        item['url'] = 'javascript:alert(1)'
        self.assertTrue(validate_item(item))

    def test_malformed_url_ports_backslashes_and_control_chars_rejected(self):
        for bad_url in (
            'https://example.com:0/path',
            'https://example.com:abc/path',
            'https://example.com/a\\b',
            'https://example.com/a\x7fb',
            'https://example.com/a\nb',
        ):
            with self.subTest(bad_url=bad_url):
                item = self._item()
                item['url'] = bad_url
                self.assertTrue(validate_item(item))

    def test_hotsearch_invalid_hot_score_rejected(self):
        for bad_score in (True, False, -5, '1_000', 3.14):
            with self.subTest(bad_score=bad_score):
                payload = fixture('hotsearch-valid.json')
                payload['providers'][0]['items'][0]['hot_score'] = bad_score
                self.assertTrue(any('hot_score' in e for e in validate_hotsearch(payload)))

    def test_duplicate_id_rejected(self):
        env = fixture('items-valid.json')
        env['items'].append(copy.deepcopy(env['items'][0]))
        self.assertTrue(validate_items_envelope(env))


if __name__ == '__main__':
    unittest.main()


class IntegrationContractTests(unittest.TestCase):
    """集成阶段并入的契约变更（INTEGRATION-NOTES 各分支请求）。"""

    def base_post(self):
        return {'id': 'x-simonw:1', 'kind': 'post', 'channel': None, 'source_id': 'x-simonw', 'source_name': 'Simon Willison',
                'title': 't', 'summary': '', 'url': '', 'published_at': '2026-11-15T08:00:00+08:00', 'lang': 'und',
                'blogger': {'platform': 'x', 'handle': 'simonw', 'display_name': 'Simon Willison', 'media': []}}

    def test_lang_und_valid_but_removed_platform_invalid(self):
        item = self.base_post()
        self.assertEqual(validate_item(item), [])
        item['blogger']['platform'] = 'grok'
        self.assertTrue(any('blogger.platform' in e for e in validate_item(item)))

    def test_image_local_and_comments_and_quote_extras(self):
        item = self.base_post()
        item['image_local'] = {'path': '/x/a.webp', 'rel': 'media/a.webp', 'width': 640, 'height': 360, 'alt': ''}
        item['blogger']['comments'] = [{'handle': 'a', 'text': 'hi', 'display_name': 'A'}]
        item['blogger']['quote'] = {'handle': 'b', 'text': 'q', 'display_name': 'B', 'url': 'https://x.com/b/1'}
        self.assertEqual(validate_item(item), [])
        item['image_local']['rel'] = '../etc/passwd'
        self.assertTrue(validate_item(item))
        item['image_local'] = {'path': '/x/a.webp'}
        item['blogger']['comments'] = [{'text': 'no handle'}]
        self.assertTrue(validate_item(item))

    def test_envelope_sources_and_platforms(self):
        env = {'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': '2026-11-15T08:00:00+08:00',
               'items': [self.base_post()], 'sources': [{'id': 'bbc-world', 'status': 'ok', 'count': 1}],
               'platforms': [{'id': 'x', 'status': 'ok'}]}
        self.assertEqual(validate_items_envelope(env), [])
        env['sources'] = [{'id': 'bbc-world'}]
        self.assertTrue(validate_items_envelope(env))
