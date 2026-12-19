"""Tests for item:841-C builder group pagination and meta.json dynamic web_sources/groups emission."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rebang.contract import schema
from rebang.site import builder as site
from tests.rebang_site_testdata import NOW, envelope, img, news


class ToolsGroupBuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.inp = self.dir / 'in'
        self.inp.mkdir()
        patcher = mock.patch.object(site, '_run_archive', lambda items, out, report: report.update(archive='test-skip'))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, name, data):
        (self.inp / name).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def build(self, **kw):
        out = self.dir / 'site'
        kw.setdefault('hot_archive_dir', self.dir / 'hot-archive')
        report = site.build(out, self.inp, now=NOW, **kw)
        return out, report

    def read(self, out, rel):
        return json.loads((out / 'data' / rel).read_text(encoding='utf-8'))

    def test_tools_group_pagination_and_meta_emission(self):
        # 35 oss-tools items push older official-blog/cookbook items past page 1 of full tools feed (D3 scenario).
        oss_items = [
            news('github-trending', 'tools', i, minutes=i,
                 title=f'owner/repo-{i}', summary=f'开源工具仓库 {i} 的中文简介。', body=f'开源工具仓库 {i} 的中文详情。')
            for i in range(35)
        ]
        # Give one official-blog item a valid banner image to confirm banner items still appear in g-official-blog.
        official_items = [
            news('google-blog', 'tools', 101, minutes=1, image=img(1),
                 title='Google AI 发布新一代推理模型', summary='谷歌官方技术博客深度解析。', body='谷歌官方技术博客完整正文。'),
            news('openai-dev-blog', 'tools', 102, minutes=40,
                 title='OpenAI 开发者平台新工具链', summary='开发者 API 最佳实践。', body='开发者 API 完整指南。'),
            news('qwen-blog', 'tools', 103, minutes=50,
                 title='通义千问 Qwen 新一代开源模型', summary='通义千问团队官方技术说明。', body='通义千问团队详细技术报告。'),
        ]
        cookbook_items = [
            news('claude-cookbooks', 'tools', 201, minutes=45,
                 title='使用工具调用构建多步智能体', summary='Claude Cookbook 实战教程。', body='教程代码与完整步骤。'),
            news('openai-cookbook', 'tools', 202, minutes=55,
                 title='结构化输出与评测流水线实践', summary='OpenAI Cookbook 示例指南。', body='完整评测脚本与说明。'),
        ]
        other_items = [
            news('bbc-world', 'current', 1, minutes=5, title='国际新闻示例', summary='时事摘要。', body='时事正文。'),
            news('mit-news-ai', 'tech-ai', 1, minutes=6, title='科技与 AI 示例', summary='科技摘要。', body='科技正文。'),
        ]
        self.write('items.json', envelope(oss_items + official_items + cookbook_items + other_items))
        out, _ = self.build()
        meta = self.read(out, 'meta.json')

        # 1. meta.json web_sources contains every enabled news source in channels.json, excluding disabled ones.
        expected_web_sources = [
            s['id']
            for c in schema.load_channels()['channels']
            for s in c['sources']
            if s.get('enabled', True) and s.get('type') in ('feed', 'page')
        ]
        self.assertEqual(meta['web_sources'], expected_web_sources)
        self.assertNotIn('guardian-world', meta['web_sources'])
        self.assertIn('anthropic-official', meta['web_sources'])
        self.assertIn('claude-cookbooks', meta['web_sources'])

        # 2. meta.json source_groups maps every grouped source accurately.
        self.assertEqual(meta['source_groups']['google-blog'], 'official-blog')
        self.assertEqual(meta['source_groups']['claude-cookbooks'], 'cookbook')
        self.assertEqual(meta['source_groups']['github-trending'], 'oss-tools')

        # 3. Only tools emits groups metadata and g-<group>/page-N.json files.
        by_slug = {c['slug']: c for c in meta['channels']}
        for slug in ('current', 'finance', 'tech-ai', 'digital'):
            self.assertNotIn('groups', by_slug[slug], f'{slug} 不应下发 groups')
            self.assertEqual(list((out / 'data' / 'channel' / slug).glob('g-*')), [], f'{slug} 不应生成分组目录')

        self.assertEqual(by_slug['tools']['groups'], [
            {'id': 'official-blog', 'name': '模型官方', 'count': 3, 'pages': 1},
            {'id': 'cookbook', 'name': 'Cookbook', 'count': 2, 'pages': 1},
            {'id': 'oss-tools', 'name': '开源工具', 'count': 35, 'pages': 2},
        ])

        # 4. Group pagination files match full format + publication_id + banner inclusion.
        pub_id = meta['publication_id']
        off_p1 = self.read(out, 'channel/tools/g-official-blog/page-1.json')
        self.assertEqual(off_p1['schema'], 'rebang.page/1')
        self.assertEqual(off_p1['channel'], 'tools')
        self.assertEqual(off_p1['group'], 'official-blog')
        self.assertEqual(off_p1['publication_id'], pub_id)
        self.assertEqual((off_p1['page'], off_p1['pages'], off_p1['total'], off_p1['has_more']), (1, 1, 3, False))
        # google-blog:101 was selected into tools.banner and MUST still appear in g-official-blog/page-1.json!
        self.assertIn('google-blog:101', [i['id'] for i in by_slug['tools']['banner']])
        self.assertEqual({i['id'] for i in off_p1['items']}, {'google-blog:101', 'openai-dev-blog:102', 'qwen-blog:103'})

        cb_p1 = self.read(out, 'channel/tools/g-cookbook/page-1.json')
        self.assertEqual((cb_p1['page'], cb_p1['pages'], cb_p1['total'], cb_p1['has_more']), (1, 1, 2, False))
        self.assertEqual({i['id'] for i in cb_p1['items']}, {'claude-cookbooks:201', 'openai-cookbook:202'})

        oss_p1 = self.read(out, 'channel/tools/g-oss-tools/page-1.json')
        oss_p2 = self.read(out, 'channel/tools/g-oss-tools/page-2.json')
        self.assertEqual((oss_p1['page'], oss_p1['pages'], oss_p1['total'], oss_p1['has_more'], len(oss_p1['items'])),
                         (1, 2, 35, True, 30))
        self.assertEqual((oss_p2['page'], oss_p2['pages'], oss_p2['total'], oss_p2['has_more'], len(oss_p2['items'])),
                         (2, 2, 35, False, 5))

        # 5. Full channel pagination and id-index remain intact (never overwritten with g-* paths).
        full_p1 = self.read(out, 'channel/tools/page-1.json')
        self.assertEqual(full_p1['total'], 39)  # 40 total minus 1 banner item
        id_index = self.read(out, 'id-index.json')
        self.assertEqual(id_index['google-blog:101'], 'meta.json')
        self.assertFalse(id_index['openai-dev-blog:102'].startswith('channel/tools/g-'))

    def test_empty_group_emits_valid_page_1_without_404(self):
        # Only oss-tools has items; official-blog and cookbook have 0 items.
        only_oss = [
            news('github-trending', 'tools', 1, minutes=5,
                 title='owner/solo-tool', summary='单个开源工具简介。', body='单个开源工具详情。')
        ]
        self.write('items.json', envelope(only_oss))
        out, _ = self.build()
        meta = self.read(out, 'meta.json')
        tools_meta = next(c for c in meta['channels'] if c['slug'] == 'tools')
        self.assertEqual(tools_meta['groups'], [
            {'id': 'official-blog', 'name': '模型官方', 'count': 0, 'pages': 1},
            {'id': 'cookbook', 'name': 'Cookbook', 'count': 0, 'pages': 1},
            {'id': 'oss-tools', 'name': '开源工具', 'count': 1, 'pages': 1},
        ])
        for gid in ('official-blog', 'cookbook'):
            empty_page = self.read(out, f'channel/tools/g-{gid}/page-1.json')
            self.assertEqual(empty_page['items'], [])
            self.assertEqual(empty_page['page'], 1)
            self.assertEqual(empty_page['pages'], 1)
            self.assertEqual(empty_page['total'], 0)
            self.assertFalse(empty_page['has_more'])
            self.assertEqual(empty_page['publication_id'], meta['publication_id'])

    def test_translated_group_item_preserves_orig_ref(self):
        translated = news(
            'anthropic-official', 'tools', 301, minutes=3,
            lang='en',
            title='Building effective agents',
            summary='Patterns for reliable agent systems.',
            body='This article describes practical patterns for building effective agents in production.',
            translated=True,
            translation={
                'title': '构建高效智能体的实践模式',
                'summary': '介绍生产环境中构建可靠智能体系统的核心模式。',
                'summary_source': 'Patterns for reliable agent systems.',
                'body': '本文介绍在生产环境中构建可靠智能体系统的实用设计模式与评测方法。',
                'engine': 'test',
                'label': '机器翻译',
            },
        )
        self.write('items.json', envelope([translated]))
        out, _ = self.build()
        full_p1 = self.read(out, 'channel/tools/page-1.json')
        grp_p1 = self.read(out, 'channel/tools/g-official-blog/page-1.json')
        self.assertEqual(len(grp_p1['items']), 1)
        ref = full_p1['items'][0].get('orig_ref')
        self.assertTrue(ref)
        self.assertEqual(grp_p1['items'][0].get('orig_ref'), ref)
        self.assertTrue((out / 'data' / 'orig' / f'{ref}.json').is_file())


if __name__ == '__main__':
    unittest.main()
