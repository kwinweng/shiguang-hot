"""第 5 步：频道内跨来源去重与同类事件合并的边界用例。全部离线合成样本（标题仿照 11/23 线上快照里真实出现过的写法）。"""
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from rebang.contract import schema
from rebang.site import builder as site
from rebang.site import dedup
from tests.rebang_site_testdata import NOW, envelope, news


def item(source, n, title, *, minutes=0, url=None, channel='tech-ai', **extra):
    it = news(source, channel, n, minutes=minutes, title=title, **extra)
    if url is not None:
        it['url'] = url
    return it


def groups(items, **kwargs):
    return [[m['id'] for m in g] for g in dedup.cluster(items, **kwargs)]


class NormUrlTests(unittest.TestCase):
    def test_tracking_params_fragment_scheme_www_and_trailing_slash_are_ignored(self):
        base = dedup.norm_url('https://www.bbc.co.uk/news/articles/c5rm')
        for variant in ('http://www.bbc.co.uk/news/articles/c5rm?at_medium=RSS&at_campaign=rss',
                        'https://bbc.co.uk/news/articles/c5rm/#0',
                        'https://www.bbc.co.uk/news/articles/c5rm?utm_source=tg&utm_medium=social'):
            self.assertEqual(dedup.norm_url(variant), base, variant)

    def test_bbc_at_params_only_dropped_on_bbc_hosts(self):
        n = dedup.norm_url
        self.assertEqual(n('https://feeds.bbc.com/news/x?at_format=one'), n('https://feeds.bbc.com/news/x'))
        self.assertEqual(n('https://bbc.com/news/x?at_custom1=a'), n('https://bbc.com/news/x'))
        self.assertNotEqual(n('https://a.test/p?at_format=one'), n('https://a.test/p?at_format=two'))
        self.assertNotEqual(n('https://notbbc.com/p?at_medium=x'), n('https://notbbc.com/p'))
        self.assertNotEqual(n('https://a.test/p?cmpid=1'), n('https://a.test/p?cmpid=2'))   # 不明确的不去

    def test_meaningful_params_still_differ_and_order_does_not_matter(self):
        self.assertNotEqual(dedup.norm_url('https://a.test/p?id=1'), dedup.norm_url('https://a.test/p?id=2'))
        self.assertEqual(dedup.norm_url('https://a.test/p?b=2&a=1'), dedup.norm_url('https://a.test/p?a=1&b=2&utm_x=9'))

    def test_generic_params_are_not_tracking(self):
        n = dedup.norm_url
        self.assertNotEqual(n('https://a.test/p?ref=101'), n('https://a.test/p?ref=202'))
        self.assertNotEqual(n('https://a.test/p?from=a'), n('https://a.test/p?from=b'))
        self.assertNotEqual(n('https://a.test/p?si=1'), n('https://a.test/p?si=2'))     # si 只在 YouTube 去
        self.assertEqual(n('https://youtu.be/abc?si=XYZ'), n('https://youtu.be/abc'))
        self.assertEqual(n('https://x.com/u/status/1?s=20&t=abc'), n('https://x.com/u/status/1'))
        self.assertNotEqual(n('https://a.test/p?s=20'), n('https://a.test/p'))
        self.assertEqual(n('https://a.test/p?fbclid=1&gclid=2'), n('https://a.test/p'))

    def test_repeated_params_keep_relative_order(self):
        n = dedup.norm_url
        self.assertNotEqual(n('https://a.test/p?id=1&id=2'), n('https://a.test/p?id=2&id=1'))
        self.assertEqual(n('https://a.test/p?id=1&b=3&id=2'), n('https://a.test/p?b=3&id=1&id=2'))

    def test_route_fragments_kept_plain_fragments_dropped(self):
        n = dedup.norm_url
        self.assertNotEqual(n('https://a.test/#/item/101'), n('https://a.test/#/item/202'))
        self.assertNotEqual(n('https://a.test/#!/a'), n('https://a.test/#!/b'))
        self.assertEqual(n('https://a.test/p#section-2'), n('https://a.test/p'))

    def test_path_case_and_mobile_host_stay_distinct(self):
        n = dedup.norm_url
        self.assertNotEqual(n('https://a.test/News/A'), n('https://a.test/news/a'))
        self.assertNotEqual(n('https://m.a.test/p'), n('https://a.test/p'))

    def test_tme_preview_path_and_non_http(self):
        self.assertEqual(dedup.norm_url('https://t.me/s/tnews365/1'), dedup.norm_url('https://t.me/tnews365/1'))
        self.assertEqual(dedup.norm_url(''), '')
        self.assertEqual(dedup.norm_url('tg://resolve?domain=x'), '')


class ClusterTests(unittest.TestCase):
    """边界用例清单（2026-11-25 第 3 轮复核到上限后改为唯一一条规则：同链接且原标题相同）：
    1. 同链接（追踪参数、http/https、尾 / 不同照算同链接）且原标题相同、不同来源、24 小时内：合并。
    2. 滚动新闻共用一个链接、标题相反（「上调」/「下调」）：不合。
    3. 仅标题相同、链接不同：不合（A、B 同题不同链接；同名「实时汇总」不同链接）。
    4. 同链接、只差大小写（100 mW / 100 MW）：不合。
    5. 同链接、只差标点（？/。）或全半角：不合。
    6. 同链接、只差首尾空白或连续空白：照合。
    7. 同链接同标题但同一来源：不合（每组每个来源最多一条）。
    8. 发布时间相差超过 24 小时不合；整组最早最晚也不超过 24 小时（0/20/40 小时三条只并一对）。
    9. 有实际含义的参数不同、非 http 链接、没有链接：不合。
    10. 打乱输入顺序 30 次，分组结果一致。
    11. 组里有今日重点标的当主条，否则最早发的。
    """

    def test_same_link_and_same_title_across_sources_merge(self):
        title = 'DeepSeek 开放全家桶应用 API'
        a = item('xhqcankao', 1, title, url='https://news.test/a?id=7&utm_source=x', minutes=30)
        b = item('zaihuapd', 2, title, url='http://www.news.test/a/?id=7#top')
        self.assertEqual(groups([a, b]), [['xhqcankao:1', 'zaihuapd:2']])

    def test_rolling_live_link_with_opposite_titles_does_not_merge(self):
        live = 'https://live.test/finance/rolling'
        a = item('pelosi3', 1, '央行宣布上调存款准备金率 0.25 个百分点', url=live, channel='finance', minutes=10)
        b = item('FinanceNewsDaily', 2, '央行宣布下调存款准备金率 0.25 个百分点', url=live, channel='finance')
        self.assertEqual(len(groups([a, b])), 2)

    def test_same_title_different_link_does_not_merge(self):
        a = item('pelosi3', 1, '央行宣布下调存款准备金率 0.25 个百分点', url='https://a.test/1', channel='finance')
        b = item('FinanceNewsDaily', 2, '央行宣布下调存款准备金率 0.25 个百分点', url='https://b.test/2', channel='finance')
        self.assertEqual(len(groups([a, b])), 2)
        self.assertEqual(len(groups([a, b], channel='finance')), 2)
        # current 频道满足路径 2 全套条件时允许跨源不同链折叠
        cur_a = item('cna-world', 11, '央行宣布下调存款准备金率 0.25 个百分点', url='https://a.test/cur1',
                     channel='current', minutes=10, summary='央行今日宣布下调金融机构存款准备金率 0.25 个百分点。')
        cur_b = item('bbc-world', 12, '央行宣布下调存款准备金率 0.25 个百分点', url='https://b.test/cur2',
                     channel='current', minutes=0, summary='央行今日宣布下调金融机构存款准备金率 0.25 个百分点。')
        self.assertEqual(groups([cur_a, cur_b], channel='current'), [['cna-world:11', 'bbc-world:12']])
        # 保留「美股盘前实时汇总」不合负例（在非 current 与 current 均被文体否决闸拦截）
        c = item('pelosi3', 3, '美股盘前实时汇总', url='https://a.test/live/1123', channel='finance')
        d = item('FinanceNewsDaily', 4, '美股盘前实时汇总', url='https://b.test/live/1124', channel='finance')
        self.assertEqual(len(groups([c, d])), 2)
        self.assertEqual(len(groups([c, d], channel='current')), 2)

    def test_case_difference_does_not_merge(self):
        url = 'https://news.test/laser'
        a = item('google-blog', 1, 'New laser hits 100 mW output', url=url, lang='en')
        b = item('techcrunch', 2, 'New laser hits 100 MW output', url=url, lang='en')
        self.assertEqual(len(groups([a, b])), 2)

    def test_punctuation_or_width_difference_does_not_merge(self):
        url = 'https://news.test/q'
        for x, y in (('苹果会推出折叠屏 iPhone 吗？', '苹果会推出折叠屏 iPhone 吗。'),
                     ('DeepSeek 开放全家桶应用 API', 'ＤｅｅｐＳｅｅｋ 开放全家桶应用 API'),
                     ('DeepSeek 开放全家桶应用 API', 'DeepSeek 开放全家桶应用 API。')):
            a = item('zaihuapd', 1, x, url=url)
            b = item('xhqcankao', 2, y, url=url)
            self.assertEqual(len(groups([a, b])), 2, (x, y))

    def test_surrounding_and_repeated_whitespace_is_ignored(self):
        url = 'https://news.test/ws'
        a = item('zaihuapd', 1, '  DeepSeek   开放全家桶应用\tAPI ', url=url, minutes=5)
        b = item('xhqcankao', 2, 'DeepSeek 开放全家桶应用 API', url=url)
        self.assertEqual(groups([a, b]), [['zaihuapd:1', 'xhqcankao:2']])

    def test_same_source_same_link_same_title_does_not_merge(self):
        url = 'https://news.test/x'
        a = item('zaihuapd', 1, '谷歌拟提前向日本提供尖端 AI 模型', url=url, minutes=5)
        b = item('zaihuapd', 2, '谷歌拟提前向日本提供尖端 AI 模型', url=url)
        self.assertEqual(len(groups([a, b])), 2)
        c = item('xhqcankao', 3, '谷歌拟提前向日本提供尖端 AI 模型', url=url, minutes=1)   # 另一来源：只和其中一条并
        got = groups([a, b, c])
        self.assertEqual(sorted(map(len, got)), [1, 2])
        self.assertIn(['zaihuapd:1', 'xhqcankao:3'], got)                # 最早那条先成组

    def test_outside_24_hours_does_not_merge_and_group_span_is_bounded(self):
        url, title = 'https://news.test/ford', '福特官宣正式进入电池业务'
        a = item('zaihuapd', 1, title, url=url, minutes=25 * 60)
        b = item('xhqcankao', 2, title, url=url)
        self.assertEqual(len(groups([a, b])), 2)
        a = item('zaihuapd', 1, title, url=url, minutes=40 * 60)
        m = item('OneMillion_AI', 3, title, url=url, minutes=20 * 60)
        b = item('xhqcankao', 2, title, url=url)
        self.assertEqual(sorted(map(len, groups([a, m, b]))), [1, 2])   # 两两相差 20 小时，整组会到 40 小时：只并一对

    def test_unusable_or_different_links_do_not_merge(self):
        t = '一条消息的同一种写法'
        for ua, ub in (('https://news.test/a?id=7', 'https://news.test/a?id=8'),
                       ('https://news.test/s?at_format=one', 'https://news.test/s?at_format=two'),
                       ('tg://resolve?domain=x', 'tg://resolve?domain=x'),
                       ('', '')):
            a = item('xhqcankao', 1, t, url=ua)
            b = item('zaihuapd', 2, t, url=ub)
            self.assertEqual(len(groups([a, b])), 2, (ua, ub))

    def test_result_is_independent_of_input_order(self):
        import random
        url, title = 'https://a.test/s', '谷歌发布 Gemini 新一代大模型'
        pool = [item('xhqcankao', 1, title, url=url, minutes=60), item('zaihuapd', 2, title, url=url, minutes=30),
                item('zaihuapd', 3, title, url=url + '?utm_medium=x', minutes=20),
                item('OneMillion_AI', 4, title, url=url, minutes=10),
                item('tnews365', 5, title, url=url, minutes=26 * 60),       # 和别的都差 24 小时以上
                item('tnews365', 6, title, url=url, minutes=5),
                item('freechinese', 7, title, url='https://b.test/other', minutes=15),
                item('freechinese', 8, title + '？', url=url, minutes=12)]
        expected = groups(pool)
        self.assertEqual(sorted(map(len, expected)), [1, 1, 1, 1, 4])     # zaihuapd:3 和 zaihuapd:2 同来源，单独一组
        rng = random.Random(20261125)
        for _ in range(30):
            shuffled = pool[:]
            rng.shuffle(shuffled)
            self.assertEqual(groups(shuffled), expected)

    def test_highlighted_member_becomes_primary(self):
        url = 'https://news.test/hl'
        a = item('xhqcankao', 1, 'DeepSeek 开放全家桶应用 API', url=url, minutes=40)
        b = item('zaihuapd', 2, 'DeepSeek 开放全家桶应用 API', url=url, highlight=True, highlight_date='2026-11-15')
        self.assertEqual(groups([a, b]), [['zaihuapd:2', 'xhqcankao:1']])

    def test_fold_returns_copies_and_does_not_mutate_input(self):
        url = 'https://news.test/fold'
        a = item('zaihuapd', 1, 'DeepSeek 开放全家桶应用 API', url=url, minutes=10)
        b = item('xhqcankao', 2, 'DeepSeek 开放全家桶应用 API', url=url, minutes=40)
        shown, folded = dedup.fold([a, b])
        self.assertEqual([i['id'] for i in shown], ['xhqcankao:2'])
        self.assertEqual([i['id'] for i in folded], ['zaihuapd:1'])
        self.assertEqual(shown[0]['merged'][0]['id'], 'zaihuapd:1')
        self.assertEqual(set(shown[0]['merged'][0]), {'id', 'source_id', 'source_name', 'title', 'url', 'published_at'})
        self.assertNotIn('merged', b)
        unique = [item('zaihuapd', 9, '一条独立的消息，和别的都不像')]
        self.assertEqual(dedup.fold(unique), (unique, []))


class SiteFoldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / 'in').mkdir()
        patcher = mock.patch.object(site, '_run_archive', lambda items, out, report: report.update(archive='test-skip'))
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, items):
        (self.dir / 'in' / 'ingest.json').write_text(json.dumps(envelope(items), ensure_ascii=False), encoding='utf-8')
        out = self.dir / 'site'
        report = site.build(out, self.dir / 'in', now=NOW, hot_archive_dir=self.dir / 'hot')
        return out / 'data', report

    def test_build_writes_primary_with_merged_refs_and_keeps_folded_items_reachable(self):
        url = 'https://news.test/deepseek'
        items = [item('google-blog', 1, 'DeepSeek 开放全家桶应用 API', url=url, minutes=10),
                 item('openai-blog', 2, 'DeepSeek 开放全家桶应用 API', url=url, minutes=40),
                 item('openai-blog', 3, '一条独立的消息，和别的都不像', minutes=50),
                 item('cna-world', 4, 'DeepSeek 开放全家桶应用 API', url=url, channel='current')]  # 别的频道不跨频道合并
        data, report = self.build(items)
        page = json.loads((data / 'channel' / 'tech-ai' / 'page-1.json').read_text(encoding='utf-8'))
        self.assertEqual([i['id'] for i in page['items']], ['openai-blog:2', 'openai-blog:3'])
        self.assertEqual([m['id'] for m in page['items'][0]['merged']], ['google-blog:1'])
        self.assertNotIn('merged', page['items'][1])
        merged = json.loads((data / 'channel' / 'tech-ai' / 'merged.json').read_text(encoding='utf-8'))
        self.assertEqual(merged['schema'], 'rebang.merged/1')
        self.assertEqual([i['id'] for i in merged['items']], ['google-blog:1'])
        self.assertEqual(schema.validate_item(merged['items'][0], 'merged'), [])
        index = json.loads((data / 'id-index.json').read_text(encoding='utf-8'))
        self.assertEqual(index['google-blog:1'], 'channel/tech-ai/merged.json')
        self.assertEqual(index['openai-blog:2'], 'channel/tech-ai/page-1.json')
        self.assertEqual(index['cna-world:4'], 'channel/current/page-1.json')
        self.assertFalse((data / 'channel' / 'current' / 'merged.json').exists())
        meta = json.loads((data / 'meta.json').read_text(encoding='utf-8'))
        tech = next(c for c in meta['channels'] if c['slug'] == 'tech-ai')
        self.assertEqual((tech['total'], tech['feed_total'], tech['merged_total']), (2, 2, 1))
        self.assertEqual(meta['counts']['news'], 4)        # 总条数不因折叠变少
        self.assertEqual(report['channels']['tech-ai']['merged'], 1)

    def test_same_raw_url_keeps_every_news_id_reachable_and_ignores_legacy_mark(self):
        url = 'https://news.test/same-article'
        items = [item('google-blog', 1, '同一篇文章的原标题', url=url, minutes=10, body='甲的正文'),
                 item('openai-blog', 2, '同一篇文章的原标题', url=url, minutes=40, body='乙的正文'),
                 item('google-blog', 3, '同一个链接换了标题再发一次', url=url, minutes=5),
                 item('hot-daily', 4, '今日重点', url=url, highlight=True, highlight_date='2026-11-15')]
        seen = []
        with mock.patch.object(site, '_run_archive', lambda its, out, report: seen.extend(i['id'] for i in its)):
            data, _ = self.build(items)
        self.assertEqual(sorted(seen), ['google-blog:1', 'google-blog:3', 'openai-blog:2'])   # 搜索索引收到每个 id
        index = json.loads((data / 'id-index.json').read_text(encoding='utf-8'))
        self.assertNotIn('hot-daily:4', index)  # 同链接的旧整理稿仍去重
        page = json.loads((data / 'channel' / 'tech-ai' / 'page-1.json').read_text(encoding='utf-8'))
        # 同链接不同标题不合；同链接同标题的两条合成一组，最早那条（openai-blog:2）当主条
        self.assertEqual([i['id'] for i in page['items']], ['google-blog:3', 'openai-blog:2'])
        self.assertFalse(any(i.get('highlight') for i in page['items']))
        self.assertNotIn('merged', page['items'][0])
        self.assertEqual([m['id'] for m in page['items'][1]['merged']], ['google-blog:1'])
        for ident in ('openai-blog:2', 'google-blog:1', 'google-blog:3'):                      # 每个 id 都能按 id-index 打开
            payload = json.loads((data / index[ident]).read_text(encoding='utf-8'))
            got = [i for i in payload.get('items', []) if i['id'] == ident]
            self.assertEqual(len(got), 1, ident)
        merged = json.loads((data / 'channel' / 'tech-ai' / 'merged.json').read_text(encoding='utf-8'))
        self.assertEqual(next(i for i in merged['items'] if i['id'] == 'google-blog:1')['body'], '甲的正文')

    def test_primary_still_validates_as_contract_item(self):
        url = 'https://news.test/deepseek'
        items = [item('google-blog', 1, 'DeepSeek 开放全家桶应用 API', url=url, minutes=10),
                 item('openai-blog', 2, 'DeepSeek 开放全家桶应用 API', url=url, minutes=40)]
        data, _ = self.build(items)
        page = json.loads((data / 'channel' / 'tech-ai' / 'page-1.json').read_text(encoding='utf-8'))
        self.assertEqual(schema.validate_item(page['items'][0], 'primary'), [])

    def test_non_utf8_percent_encoded_query_bytes_do_not_collide(self):
        u_ff = 'https://news.test/a?x=%FF&utm_source=tg'
        u_fe = 'https://news.test/a?x=%FE&utm_source=tg'
        self.assertNotEqual(dedup.norm_url(u_ff), dedup.norm_url(u_fe))
        items = [item('google-blog', 1, '同标题', url=u_ff, minutes=10),
                 item('openai-blog', 2, '同标题', url=u_fe, minutes=15)]
        self.assertEqual(len(dedup.cluster(items)), 2)

    def test_fold_tie_break_is_independent_of_input_order_with_legacy_marks(self):
        url = 'https://news.test/same-ts'
        a = item('google-blog', 1, '同时间新闻', url=url, minutes=10)
        b = item('openai-blog', 2, '同时间新闻', url=url, minutes=10, highlight=True)
        hl = item('hot-daily', 9, '重点标题', url=url, minutes=10, highlight=True, highlight_date='2026-11-25')
        data1, _ = self.build([a, b, hl])
        data2, _ = self.build([b, a, hl])
        p1 = json.loads((data1 / 'channel' / 'tech-ai' / 'page-1.json').read_text(encoding='utf-8'))
        p2 = json.loads((data2 / 'channel' / 'tech-ai' / 'page-1.json').read_text(encoding='utf-8'))
        self.assertEqual(p1, p2)
        self.assertEqual([i['id'] for i in p1['items']], ['google-blog:1'])
        self.assertEqual([i['id'] for i in p1['items'][0]['merged']], ['openai-blog:2'])
        self.assertNotIn('highlight', p1['items'][0])

    def test_current_path2_build_preserves_counts_merged_and_id_index_while_skipping_other_channels(self):
        # current 频道：异源异链同事件（不同英文原标题，经中文闸门后公开中文一致）触发路径 2 折叠；
        # 早发空摘要让位给后发非空中文摘要；非 current 频道同标题不同链绝不触发路径 2。
        cur_early_empty = item(
            'cna-world', 301, 'Official says Eisenkot expected to meet Trump in Florida',
            url='https://cna.test/eisenkot-florida', channel='current', minutes=60, lang='en',
            summary='', body='English report body for Eisenkot Florida visit.',
            translated=True, translation={
                'title': '一名官员称，以色列的艾森科特预计本月在佛罗里达与特朗普会面',
                'summary': '', 'summary_source': '',
                'body': '这是早发快讯的中文正文。', 'label': '机器翻译', 'engine': 'test',
            },
        )
        cur_later_zh = item(
            'bbc-world', 302, 'Trump to host Israeli PM in Florida next week',
            url='https://bbc.test/trump-florida-israeli-pm', channel='current', minutes=10, lang='en',
            summary='First meeting since forming coalition.', body='BBC English report body for Florida visit.',
            translated=True, translation={
                'title': '特朗普下周将在佛罗里达接待以色列新总理艾森科特',
                'summary': '以色列新总理艾森科特本月将在佛罗里达与特朗普首次会面。',
                'summary_source': 'First meeting since forming coalition.',
                'body': '这是后发详细报道的中文正文。', 'label': '机器翻译', 'engine': 'test',
            },
        )
        fin_a = item('chattymoney', 303, '央行宣布下调存款准备金率 0.25 个百分点',
                     url='https://fin.test/a', channel='finance', minutes=20,
                     summary='央行宣布下调金融机构存款准备金率 0.25 个百分点。')
        fin_b = item('net-interest', 304, '央行宣布下调存款准备金率 0.25 个百分点',
                     url='https://fin.test/b', channel='finance', minutes=10,
                     summary='央行宣布下调金融机构存款准备金率 0.25 个百分点。')

        data, report = self.build([cur_early_empty, cur_later_zh, fin_a, fin_b])
        cur_page = json.loads((data / 'channel' / 'current' / 'page-1.json').read_text(encoding='utf-8'))
        self.assertEqual([i['id'] for i in cur_page['items']], ['bbc-world:302'])
        self.assertEqual([m['id'] for m in cur_page['items'][0]['merged']], ['cna-world:301'])
        self.assertTrue(cur_page['items'][0]['merged'][0]['chinese_release'])
        cur_merged = json.loads((data / 'channel' / 'current' / 'merged.json').read_text(encoding='utf-8'))
        self.assertEqual([i['id'] for i in cur_merged['items']], ['cna-world:301'])
        self.assertTrue(cur_merged['items'][0]['chinese_release'])
        self.assertEqual(cur_merged['items'][0]['body'], '这是早发快讯的中文正文。')
        self.assertTrue(cur_page['items'][0]['chinese_release'])
        self.assertEqual(cur_page['items'][0]['body'], '这是后发详细报道的中文正文。')
        self.assertFalse((data / 'channel' / 'finance' / 'merged.json').exists())

        index = json.loads((data / 'id-index.json').read_text(encoding='utf-8'))
        self.assertEqual(index['bbc-world:302'], 'channel/current/page-1.json')
        self.assertEqual(index['cna-world:301'], 'channel/current/merged.json')
        self.assertEqual(index['chattymoney:303'], 'channel/finance/page-1.json')
        self.assertEqual(index['net-interest:304'], 'channel/finance/page-1.json')

        meta = json.loads((data / 'meta.json').read_text(encoding='utf-8'))
        cur_meta = next(c for c in meta['channels'] if c['slug'] == 'current')
        fin_meta = next(c for c in meta['channels'] if c['slug'] == 'finance')
        self.assertEqual((cur_meta['total'], cur_meta['merged_total']), (1, 1))
        self.assertEqual((fin_meta['total'], fin_meta['merged_total']), (2, 0))
        self.assertEqual(meta['counts']['news'], 4)   # 零硬删
        self.assertEqual(report['channels']['current']['merged'], 1)


class CurrentEventFoldRedTeamTests(unittest.TestCase):
    """PR-2 路径 2（current 频道保守同题跨源折叠）红队边界回归测试（纯合成样本）。"""

    def cur(self, source, n, title, *, minutes=0, summary='', url=None, **extra):
        return item(
            source, n, title,
            channel='current', minutes=minutes, summary=summary,
            url=url or f'https://{source}.test/story/{n}',
            **extra,
        )

    def test_1_random_input_orders_produce_byte_identical_primary_and_merged(self):
        import random
        pool = [
            self.cur('cna-world', 1, '以色列新政府批准对10月7日失误展开调查', minutes=90,
                     summary='以色列新政府一致批准对2023年10月7日袭击失误展开独立调查。'),
            self.cur('npr-world', 2, '以色列新政府启动10月7日袭击独立调查', minutes=60,
                     summary='以色列新总理艾森科特启动对10月7日袭击失误的独立调查。'),
            self.cur('bbc-world', 3, '以色列新内阁批准10月7日袭击事件调查', minutes=20,
                     summary='以色列新内阁批准对2023年10月7日袭击失误开展独立调查。'),
            self.cur('cna-world', 4, '以色列新政府批准对10月7日失误展开调查（同源再发）', minutes=10,
                     summary='以色列新政府一致批准对2023年10月7日袭击失误展开独立调查。'),
            self.cur('dw-world', 5, '微软故障引发混乱后，IndiGo 航班恢复运营', minutes=40,
                     summary='微软云系统故障造成印度廉价航空 IndiGo 航班停摆数小时后恢复运营。'),
            self.cur('bbc-world', 6, '微软故障后，印度最大航空 IndiGo 取消多架航班', minutes=50,
                     summary='微软云系统故障引发印度机场混乱，IndiGo 航班在停摆后逐步恢复。'),
        ]
        preferred = {'npr-world:2'}
        baseline = json.dumps(dedup.fold(pool, channel='current', preferred=preferred), sort_keys=True, ensure_ascii=False)
        rng = random.Random(20261215)
        for _ in range(20):
            shuffled = pool[:]
            rng.shuffle(shuffled)
            got = json.dumps(dedup.fold(shuffled, channel='current', preferred=preferred), sort_keys=True, ensure_ascii=False)
            self.assertEqual(got, baseline)

    def test_2_no_transitive_snowball_when_a_c_do_not_match(self):
        # A 与 B 匹配、B 与 C 匹配，但 A 与 C 不满足配对条件（且数值冲突/无共同锚点），绝不传递成 3 篇一组
        a = self.cur('cna-world', 1, '北港风电项目装机容量达 100 mW，进入测试阶段', minutes=60,
                     summary='北港风电项目完成海上升压站吊装，装机容量 100 mW，进入并网测试阶段。')
        b = self.cur('bbc-world', 2, '北港风电项目完成吊装并进入并网测试阶段', minutes=30,
                     summary='北港风电项目完成海上升压站吊装，并进入并网测试阶段，预计下季投产。')
        c = self.cur('npr-world', 3, '北港风电项目装机容量达 200 mW，进入测试阶段', minutes=10,
                     summary='北港风电项目完成海上升压站吊装，装机容量 200 mW，进入并网测试阶段。')
        # 确认两两关系：A-B 合、B-C 合、A-C 不合
        self.assertEqual(len(groups([a, b], channel='current')), 1)
        self.assertEqual(len(groups([b, c], channel='current')), 1)
        self.assertEqual(len(groups([a, c], channel='current')), 2)
        # 三篇一起输入：绝不成 3 篇一组（A+B 成组，C 独立）
        got = groups([a, b, c], channel='current')
        self.assertEqual(sorted(map(len, got)), [1, 2])
        self.assertIn(['cna-world:1', 'bbc-world:2'], got)
        self.assertIn(['npr-world:3'], got)

    def test_3_same_source_two_articles_plus_other_source_keeps_duplicate_source_standalone(self):
        a = self.cur('cna-world', 1, '比利时政府因预算谈判失败而辞职', minutes=60,
                     summary='比利时国王接受首相因国家预算谈判失败提交的辞呈。')
        b = self.cur('cna-world', 2, '比利时政府因预算谈判失败辞职后续', minutes=40,
                     summary='比利时国王接受首相因国家预算谈判失败提交的辞呈，并指示处理日常事务。')
        c = self.cur('bbc-world', 3, '比利时首相因预算谈判失败辞职', minutes=20,
                     summary='比利时首相在国家预算谈判失败后向国王提交辞呈。')
        got = groups([a, b, c], channel='current')
        self.assertEqual(sorted(map(len, got)), [1, 2])
        self.assertIn(['cna-world:1', 'bbc-world:3'], got)
        self.assertIn(['cna-world:2'], got)

    def test_4_preferred_marked_member_always_wins_primary_in_three_way_group(self):
        # 3 篇组：仅最晚发布的 bbc-world:3 在 preferred 中；cna-world:1 最早且带遗留 highlight 与大图，
        # npr-world:2 带 fold_preferred；仍必须由 preferred 中的 bbc-world:3 当主条。
        a = self.cur('cna-world', 1, '加拿大将设立首个对外间谍机构收集外交情报', minutes=90,
                     summary='加拿大总理表示将建立首个对外间谍机构，收集贸易和外交情报。',
                     highlight=True, highlight_date='2026-11-15',
                     image={'url': 'https://img.test/a.png', 'width': 1200, 'height': 675})
        b = self.cur('npr-world', 2, '加拿大宣布建立首个对外间谍机构收集贸易情报', minutes=45,
                     summary='加拿大宣布建立首个对外间谍机构，用于收集贸易和外交情报。',
                     fold_preferred=True)
        c = self.cur('bbc-world', 3, '卡尼称加拿大悄然建立首个对外间谍机构', minutes=5,
                     summary='加拿大总理卡尼表示，该国一直悄然建立首个对外间谍机构以收集贸易和外交情报。')
        got = groups([a, b, c], channel='current', preferred={'bbc-world:3'})
        self.assertEqual(got, [['bbc-world:3', 'cna-world:1', 'npr-world:2']])
        # 无 preferred 时，fold_preferred 优先于遗留 highlight
        got_no_pref = groups([a, b, c], channel='current')
        self.assertEqual(got_no_pref, [['npr-world:2', 'cna-world:1', 'bbc-world:3']])
        # 无 preferred 且无 fold_preferred 时，忽略遗留 highlight（最早的 a 胜，而非带 highlight 的后来者）
        a_plain = dict(a)
        a_plain.pop('highlight')
        a_plain.pop('highlight_date')
        c_legacy_hl = dict(c, highlight=True, highlight_date='2026-11-15')
        self.assertEqual(groups([a_plain, c_legacy_hl], channel='current'), [['cna-world:1', 'bbc-world:3']])

    def test_5_early_empty_summary_yields_to_later_nonempty_zh_summary_and_image_does_not_steal(self):
        early_empty = self.cur('cna-world', 1, '一名官员称，以色列的艾森科特预计本月在佛罗里达与特朗普会面', minutes=120,
                               summary='', image={'url': 'https://img.test/big.png', 'width': 1200, 'height': 675})
        later_ascii = self.cur('npr-world', 2, '以色列新总理艾森科特预计本月在佛罗里达会见特朗普', minutes=60,
                               summary='   ASCII only summary   ')
        latest_zh = self.cur('bbc-world', 3, '特朗普下周将在佛罗里达接待以色列新总理艾森科特', minutes=10,
                             summary='这是以色列新总理艾森科特首次在佛罗里达与特朗普会面。')
        self.assertEqual(groups([early_empty, latest_zh], channel='current'), [['bbc-world:3', 'cna-world:1']])
        self.assertEqual(groups([later_ascii, latest_zh], channel='current'), [['bbc-world:3', 'npr-world:2']])
        # 双方均无有效中文摘要时拒绝路径 2
        self.assertEqual(len(groups([early_empty, later_ascii], channel='current')), 2)

    def test_6_other_four_channels_never_trigger_path2_while_path1_still_works(self):
        for slug in ('finance', 'tech-ai', 'digital', 'tools'):
            a = item('src-a', 1, '比利时政府因预算谈判失败而辞职', channel=slug, minutes=30,
                     url=f'https://a.test/{slug}/1', summary='比利时国王接受首相因预算谈判失败提交的辞呈。')
            b = item('src-b', 2, '比利时首相因预算谈判失败辞职', channel=slug, minutes=10,
                     url=f'https://b.test/{slug}/2', summary='比利时首相因预算谈判失败向国王提交辞呈。')
            self.assertEqual(len(groups([a, b], channel=slug)), 2, slug)
            # 路径 1 同链同标题在这 4 个频道照常生效
            same_url = f'https://shared.test/{slug}/exact'
            p1a = item('src-a', 10, 'Exact Same Headline', channel=slug, minutes=30, url=same_url)
            p1b = item('src-b', 11, 'Exact Same Headline', channel=slug, minutes=10, url=same_url + '?utm_source=x')
            self.assertEqual(groups([p1a, p1b], channel=slug), [['src-a:10', 'src-b:11']], slug)

    def test_7_negatives_veto_gate_dates_small_ints_numeric_conflict_span_and_df(self):
        # (a) G20 普京不同说话人负例
        g20_a = self.cur('cna-world', 1, '特朗普主办二十国集团峰会，克里姆林宫称普京线上出席“积极”', minutes=20,
                         summary='')
        g20_b = self.cur('bbc-world', 2, '伯纳姆表示，如果普京通过视频参加二十国集团峰会，他将点名批评普京', minutes=10,
                         summary='总理表示，在与俄罗斯总统的任何会晤中，他都将要求立即在乌克兰实现停火。')
        self.assertEqual(len(groups([g20_a, g20_b], channel='current')), 2)

        # (b) 同国不同事负例
        il_a = self.cur('cna-world', 3, '以色列新政府批准对国家调查10月7日失误', minutes=30,
                        summary='这一致批准是在前领导人内塔尼亚胡多年来拒绝设立此类调查之后作出的。')
        il_b = self.cur('bbc-world', 4, '以色列新领导人尽管语气有所转变，仍重申要摧毁哈马斯', minutes=10,
                        summary='以色列新领导人发表讲话，强调国防军将继续打击加沙武装组织。')
        self.assertEqual(len(groups([il_a, il_b], channel='current')), 2)

        # (c) 文体否决词 + Live 词边界（防误伤 Oliver/deliver）+ 疑问句
        for veto_word in ('独家', '解析', '前瞻', '深度', '评论', '专栏', '图集', '实测', '评测',
                          '回顾', '直播', '实时', '汇总', '早报', '晚报', '每日', '周报', 'Live',
                          '如何', '为何', '为什么', '是否应', '吗？', '吗?', '意味着什么'):
            va = self.cur('cna-world', 10, f'{veto_word}：比利时政府因预算谈判失败而辞职', minutes=20,
                          summary='比利时政府因预算谈判失败辞职。')
            vb = self.cur('bbc-world', 11, '比利时首相因预算谈判失败辞职', minutes=10,
                          summary='比利时首相因预算谈判失败辞职。')
            self.assertEqual(len(groups([va, vb], channel='current')), 2, veto_word)
        q_a = self.cur('cna-world', 12, '比利时政府因预算谈判失败辞职？', minutes=20,
                       summary='比利时政府因预算谈判失败辞职。')
        q_b = self.cur('bbc-world', 13, '比利时首相因预算谈判失败辞职', minutes=10,
                       summary='比利时首相因预算谈判失败辞职。')
        self.assertEqual(len(groups([q_a, q_b], channel='current')), 2)
        # 词边界：Oliver / deliver 不能被 Live 误伤
        ok_a = self.cur('cna-world', 14, 'Oliver 船队向港口 deliver 救援物资遭无人机拦截', minutes=20,
                        summary='Oliver 船队向港口运送救援物资途中遭无人机拦截。')
        ok_b = self.cur('bbc-world', 15, 'Oliver 船队 deliver 港口救援物资遭无人机拦截', minutes=10,
                        summary='Oliver 船队向港口运送救援物资途中遭无人机拦截。')
        self.assertEqual(len(groups([ok_a, ok_b], channel='current')), 1)

        # (d) ±1 天日期、星期词、<=3 位无单位小整数不计入 spec
        d_a = self.cur('cna-world', 20, '周一11月15日通报 200 例甲事件', minutes=20,
                       summary='周一11月15日通报 200 例甲事件详情。')
        d_b = self.cur('bbc-world', 21, '周一11月15日通报 200 例乙事件', minutes=10,
                       summary='周一11月15日通报 200 例乙事件详情。')
        self.assertEqual(len(groups([d_a, d_b], channel='current')), 2)
        # 同理验证昨天 11月14日、明天 11月16日、星期一、礼拜一均不进 spec
        for dt_txt in ('11月14日', '11月15日', '11月16日', '星期一', '礼拜一'):
            sp, _ = dedup._extract_features(f'{dt_txt} 42 200', dedup._when(d_a), for_spec=True)
            self.assertEqual(sp, {}, dt_txt)

        # (e) 同单位明确数值冲突否决（含 SI 大小写 mW vs MW）与等价数值放行（3.5% vs 3.50%）
        for ta, tb in (
            ('新型激光器输出功率达 100 mW 打破纪录', '新型激光器输出功率达 200 mW 打破纪录'),
            ('新型激光器输出功率达 100 mW 打破纪录', '新型激光器输出功率达 100 MW 打破纪录'),
            ('央行将基准利率下调至 3.5% 应对通胀', '央行将基准利率下调至 4.2% 应对通胀'),
        ):
            na = self.cur('cna-world', 30, ta, minutes=20, summary=ta)
            nb = self.cur('bbc-world', 31, tb, minutes=10, summary=tb)
            self.assertEqual(len(groups([na, nb], channel='current')), 2, (ta, tb))
        eq_a = self.cur('cna-world', 32, '央行将基准利率下调至 3.5% 应对通胀', minutes=20,
                        summary='央行宣布将基准利率下调至 3.5% 以应对通胀放缓。')
        eq_b = self.cur('bbc-world', 33, '央行将基准利率下调至 3.50% 应对通胀', minutes=10,
                        summary='央行宣布将基准利率下调至 3.50% 以应对通胀放缓。')
        self.assertEqual(len(groups([eq_a, eq_b], channel='current')), 1)

        # (f) >24h 跨度不合
        old_a = self.cur('cna-world', 40, '比利时政府因预算谈判失败而辞职', minutes=25 * 60,
                         summary='比利时政府因预算谈判失败提交辞呈。')
        new_b = self.cur('bbc-world', 41, '比利时首相因预算谈判失败辞职', minutes=0,
                         summary='比利时首相因预算谈判失败提交辞呈。')
        self.assertEqual(len(groups([old_a, new_b], channel='current')), 2)

        # (g) 高 DF 泛词不撑起 spec（DF >= max(5, ceil(N * 0.15))），同时 3–4 家同报不误杀事件锚点
        flood = [
            self.cur('dw-world', 50 + k, f'海湾峰会代表讨论气候议题第{k}场', minutes=k * 10,
                     summary=f'海湾峰会第{k}场气候议题讨论记录。')
            for k in range(5)
        ]
        pair_a = self.cur('cna-world', 60, '海湾峰会代表就港口安保表态', minutes=5,
                          summary='海湾峰会代表讨论港口安保合作框架。')
        pair_b = self.cur('bbc-world', 61, '海湾峰会代表围绕航运税率磋商', minutes=2,
                          summary='海湾峰会代表讨论航运税率合作框架。')
        got_df = groups(flood + [pair_a, pair_b], channel='current')
        self.assertFalse(any({'cna-world:60', 'bbc-world:61'} <= set(g) for g in got_df))
        # 3 家同报同一新闻（DF = 3 < 5）不能误杀核心事件锚点
        tri = [
            self.cur('cna-world', 70, '瑞安航空与 Jet2 遭遇乘客数据泄露', minutes=30,
                     summary='欧洲廉航瑞安航空与 Jet2 发生乘客数据泄露事件。'),
            self.cur('bbc-world', 71, '瑞安航空和 Jet2 确认乘客数据泄露', minutes=20,
                     summary='瑞安航空和 Jet2 确认发生乘客数据泄露事件。'),
            self.cur('npr-world', 72, '数据泄露波及瑞安航空及 Jet2 乘客', minutes=10,
                     summary='乘客数据泄露波及瑞安航空及 Jet2 两家航司。'),
        ]
        self.assertEqual(len(groups(tri, channel='current')), 1)

        # (h) 严格文本隔离：路径 2 只用公开中文 title + summary[:200]，绝不混用英文 title_key
        iso_a = self.cur('cna-world', 80, '北港大桥正式通车便利两岸居民', minutes=20,
                         summary='北港大桥今日正式通车，缩短两岸通勤时间。')
        iso_b = self.cur('bbc-world', 81, '北港大桥今日正式通车缓解拥堵', minutes=10,
                         summary='北港大桥今日正式通车，大幅缓解两岸交通拥堵。')
        got_iso = groups([iso_a, iso_b], channel='current',
                         title_key=lambda it: 'Completely Different Alpha' if it['id'] == 'cna-world:80' else 'Totally Unrelated Beta')
        self.assertEqual(got_iso, [['cna-world:80', 'bbc-world:81']])
        # 反向验证：即使 title_key 完全相同（英文），公开中文截然不同且链接不同时路径 2 也不合
        iso_c = self.cur('cna-world', 82, '冰岛火山喷发迫使周边居民撤离', minutes=20,
                         summary='冰岛雷克雅内斯半岛火山喷发，熔岩逼近道路。')
        iso_d = self.cur('bbc-world', 83, '南极科考站启动冬季补给任务', minutes=10,
                         summary='破冰船抵达南极科考站完成冬季补给。')
        got_iso_neg = groups([iso_c, iso_d], channel='current', title_key=lambda _it: 'Identical Raw English Headline')
        self.assertEqual(len(got_iso_neg), 2)

    def test_8_r1_five_regression_negatives_from_real_snapshots_never_fold(self):
        # (1) 选前预告 vs 选举结果（12-08，240816d4a）
        gambia_pre = self.cur(
            'dw-world', 801, '巴罗在冈比亚总统选举中寻求第三个任期',
            url='https://www.dw.com/en/barrow-seeking-third-term-in-gambia-s-presidential-election/a-80147951',
            published_at='2026-12-06T13:56:00+08:00',
            summary='民调显示，现任总统阿达马·巴罗有望第三次赢得选举，尽管选民对通货膨胀和该国不稳定的电力供应日益担忧。',
        )
        gambia_res = self.cur(
            'bbc-world', 802, '冈比亚总统在激烈选举中赢得第三个任期',
            url='https://www.bbc.co.uk/news/articles/cxq6ejrddn1vo',
            published_at='2026-12-07T02:53:33+08:00',
            summary='结果显示，阿达马·巴罗以微弱优势击败其主要对手、前副总统乌赛努·达尔博。',
        )
        self.assertEqual(len(groups([gambia_pre, gambia_res], channel='current')), 2)

        # (2) 政策预告 vs 落地结果（12-10，839c524da）
        fed_pre = self.cur(
            'cna-world', 803, '预计美联储将在对抗持续通胀中加息',
            url='https://www.channelnewsasia.com/world/federal-reserve-expected-raise-rates-sustained-inflation-6647966',
            published_at='2026-12-09T15:31:00+08:00',
            summary='顽固的通胀和强劲的增长使美联储有望在周三将美国利率上调25个基点。',
        )
        fed_res = self.cur(
            'bbc-world', 804, '美联储上调美国利率，并暗示 2027 年可能进一步加息',
            url='https://www.bbc.co.uk/news/articles/cxlylp5lg25vo',
            published_at='2026-12-10T05:02:37+08:00',
            summary='此前，特朗普称较高利率“非常不公平”，并表示较低利率将有助于政府偿还债务。',
        )
        self.assertEqual(len(groups([fed_pre, fed_res], channel='current')), 2)

        # (3) 同主题不同事件：罚单 vs 调查报告（12-10，a8dce2f39）
        tiktok_fine = self.cur(
            'cna-world', 805, '澳大利亚就社交媒体禁令首次对TikTok开出罚单',
            url='https://www.channelnewsasia.com/world/australia-fine-tiktok-social-media-ban-6653726',
            published_at='2026-12-09T19:27:52+08:00',
            summary='TikTok因未能提供详细说明其遵守澳大利亚青少年社交媒体禁令情况的文件，被处以36.4万澳元（24万美元）罚款。',
        )
        tiktok_survey = self.cur(
            'bbc-world', 806, '调查显示，澳大利亚社交媒体禁令实施后，使用Instagram和TikTok的儿童数量比之前更多',
            url='https://www.bbc.co.uk/news/articles/c64gn0jqnp09o',
            published_at='2026-12-10T11:04:24+08:00',
            summary='报告显示，使用十个平台中八个平台的儿童数量比禁令生效前更多。',
        )
        self.assertEqual(len(groups([tiktok_fine, tiktok_survey], channel='current')), 2)

        # (4) 人物特稿 vs 后续事件（12-11 3616e6b2a & 12-12 d5fa8cc79）
        eisenkot_profile = self.cur(
            'cna-world', 807, '艾森科特，那位击败内塔尼亚胡的低调以色列前将军',
            url='https://www.channelnewsasia.com/world/eisenkot-israeli-ex-general-netanyahu-6709876',
            published_at='2026-12-11T14:25:00+08:00',
            summary='以色列新任总理加迪·艾森科特承诺修复与世界其他国家的关系，这些关系在本雅明·内塔尼亚胡执政期间严重受损，尤其是在加沙问题上。',
        )
        eisenkot_cabinet = self.cur(
            'bbc-world', 808, '以色列总理加迪·艾森科特罢免内塔尼亚胡后主持首次内阁会议',
            url='https://www.bbc.co.uk/news/articles/cvj6lg1nk2p2o-cabinet',
            published_at='2026-12-11T12:22:31+08:00',
            summary='这位前军方首脑在接替以色列任职时间最长的总理后誓言要“改变国家的方向”，并得到了特朗普的祝贺。',
        )
        eisenkot_trump = self.cur(
            'bbc-world', 809, '特朗普祝贺以色列新总理艾森科特，内塔尼亚胡誓言继续抗争',
            url='https://www.bbc.co.uk/news/articles/cvj6lg1nk2p2o',
            published_at='2026-12-11T19:40:39+08:00',
            summary='美国总统邀请加迪·艾森科特访问白宫，此前新一届以色列政府推翻本雅明·内塔尼亚胡后上台执政。',
        )
        self.assertEqual(len(groups([eisenkot_profile, eisenkot_cabinet], channel='current')), 2)
        self.assertEqual(len(groups([eisenkot_profile, eisenkot_trump], channel='current')), 2)

        # (5) 无摘要场景负例（含预告 vs 动作，及双空无摘要仅共享人名+国名）
        no_sum_a = self.cur('cna-world', 810, '特朗普称将访问以色列', minutes=20, summary='')
        no_sum_b = self.cur('bbc-world', 811, '特朗普批评以色列空袭', minutes=10, summary='')
        self.assertEqual(len(groups([no_sum_a, no_sum_b], channel='current')), 2)
        no_sum_c = self.cur('cna-world', 812, '特朗普访问以色列', minutes=20, summary='')
        self.assertEqual(len(groups([no_sum_c, no_sum_b], channel='current')), 2)

        # 额外同步校验：文体否决新增的人物特稿与调查报告信号均生效
        for genre_word in ('特写', '谁是', '人物：', '研究显示', '报告显示', '数据显示', '民调显示', '统计显示'):
            ga = self.cur('cna-world', 820, f'{genre_word}比利时政府因预算谈判失败而辞职', minutes=20,
                          summary='比利时政府因预算谈判失败辞职。')
            gb = self.cur('bbc-world', 821, '比利时首相因预算谈判失败辞职', minutes=10,
                          summary='比利时首相因预算谈判失败辞职。')
            self.assertEqual(len(groups([ga, gb], channel='current')), 2, genre_word)

    def test_9_path1_runs_first_and_cannot_be_split_by_earlier_path2_item(self):
        # C(npr-world) 最早发布且与 A(cna-world) 满足路径 2；A 与 B(bbc-world) 满足路径 1（同规范链接+同原标题），
        # 但 C 与 B 不满足路径 2。路径 1 优先成组必须保住 [A, B]，绝不能让 C 拆散路径 1。
        shared_url = 'https://shared.test/belgium-resign'
        shared_raw_title = 'Belgium PM resigns after budget talks fail'
        c_early = self.cur('npr-world', 1, '比利时政府因预算谈判失败辞职，国王接受辞呈', minutes=90,
                           url='https://npr.test/belgium',
                           summary='比利时国王接受首相因预算谈判失败提交的辞呈。')
        a_p1 = self.cur('cna-world', 2, '比利时政府因预算谈判失败辞职，国王接受辞呈', minutes=40,
                        url=shared_url,
                        summary='比利时国王接受首相因预算谈判失败提交的辞呈。')
        b_p1 = self.cur('bbc-world', 3, '完全不同措辞的公开中文标题', minutes=10,
                        url=shared_url + '?utm_source=rss',
                        summary='这段摘要完全不与前面重合。')
        raw_map = {'cna-world:2': shared_raw_title, 'bbc-world:3': shared_raw_title, 'npr-world:1': 'Other raw title'}
        got = groups([c_early, a_p1, b_p1], channel='current', title_key=lambda it: raw_map[it['id']])
        self.assertEqual(sorted(map(len, got)), [1, 2])
        self.assertIn(['cna-world:2', 'bbc-world:3'], got)
        self.assertIn(['npr-world:1'], got)

    def test_10_extreme_timestamps_do_not_raise_overflow_error(self):
        extremes = [
            self.cur('cna-world', 901, '北极航道破冰船完成年度科考任务', published_at='0001-01-01T00:00:00+08:00',
                     summary='破冰船顺利返回母港并公布海冰观测数据。'),
            self.cur('bbc-world', 902, '太平洋海底火山监测站启用新型传感器', published_at='9999-12-31T23:59:59+00:00',
                     summary='海洋地质团队布设深海压力传感器追踪海底活动。'),
            self.cur('npr-world', 903, '南美高原天文台公布最新射电望远镜图像', published_at='9999-12-31T23:59:59-08:00',
                     summary='科研团队利用高海拔射电阵列拍摄遥远星系尘埃结构。'),
        ]
        # 直接核验极端边界时间在 _adjacent_dates 与 fold 均安全降级不抛 OverflowError
        for raw_ts in ('0001-01-01T00:00:00+08:00', '9999-12-31T23:59:59+00:00', '9999-12-31T23:59:59-08:00'):
            dt = dedup._when({'published_at': raw_ts})
            self.assertIsInstance(dedup._adjacent_dates(dt), frozenset)
        shown, folded = dedup.fold(extremes, channel='current')
        self.assertEqual(len(shown), 3)
        self.assertEqual(folded, [])

    def test_11_non_ascii_digits_redos_guard_completes_under_half_second(self):
        import time
        huge_arabic_digits = '٠١٢٣٤٥٦٧٨٩' * 2000  # 20,000 non-ASCII digits
        a = self.cur('cna-world', 911, f'测试标题 {huge_arabic_digits} 结尾', minutes=20,
                     summary=f'测试摘要 {huge_arabic_digits} 结尾')
        b = self.cur('bbc-world', 912, f'测试标题 {huge_arabic_digits} 另一结尾', minutes=10,
                     summary=f'测试摘要 {huge_arabic_digits} 另一结尾')
        t0 = time.monotonic()
        shown, folded = dedup.fold([a, b], channel='current')
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, f'Non-ASCII digit input took too long: {elapsed:.3f}s')
        self.assertEqual(len(shown) + len(folded), 2)


if __name__ == '__main__':
    unittest.main()
