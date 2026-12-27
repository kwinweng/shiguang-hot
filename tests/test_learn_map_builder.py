"""Offline builder integration tests for item:1041 PR-3 (`#/learn` projection in `rebang/site/builder.py`).

All test artifacts live exclusively inside `tempfile.TemporaryDirectory` (zero `var/` residue).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from rebang.bloggers.common import blocks_text
from rebang.learn_map import generate as lm_generate
from rebang.learn_map.schema import (
    FIXED_SUBTOPICS,
    ISSUE_ARCHIVE_SCHEMA,
    SITE_DATA_SCHEMA,
    TRIAL_END_ISO,
    TRIAL_ID,
    make_provenance,
)
from rebang.longform_points.verify import compute_content_hash
from rebang.site import builder

BEIJING = timezone(timedelta(hours=8))
VALID_NOW = datetime(2027, 1, 3, 10, 5, 0, tzinfo=BEIJING)


def _make_news_item(
    item_id: str,
    *,
    source_id: str = 'openai-blog',
    source_name: str = 'OpenAI 官方博客',
    channel: str = 'tools',
    title: str = '推理模型架构演进分析',
    url: str = 'https://openai.com/index/reasoning-map-1',
    published_at: str = '2027-01-02T08:00:00+08:00',
    blocks: list[dict[str, str]] | None = None,
) -> dict:
    if blocks is None:
        blocks = [
            {'type': 'p', 'text': '我们在多步数学与代码基准上验证了长链推理模型的训练稳定性与评测方法。'},
            {'type': 'p', 'text': '实验显示该方法在复杂规划任务上比基线提升了 14.2%，但仍受限于验证器覆盖率。'},
        ]
    return {
        'id': item_id,
        'kind': 'news',
        'source_id': source_id,
        'source_name': source_name,
        'channel': channel,
        'title': title,
        'summary': blocks[0]['text'],
        'body': blocks_text(blocks),
        'blocks': blocks,
        'web_body_source': 'article',
        'url': url,
        'published_at': published_at,
        'published_at_verified': True,
        'fetched_at': '2027-01-03T09:00:00+08:00',
        'lang': 'zh',
        'translated': False,
    }


def _write_envelope(in_dir: Path, items: list[dict], filename: str = 'news.json') -> None:
    in_dir.mkdir(parents=True, exist_ok=True)
    envelope = {
        'schema': 'rebang.items/1',
        'producer': 'ingest',
        'generated_at': '2027-01-03T09:30:00+08:00',
        'items': items,
    }
    (in_dir / filename).write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')


def _make_archive_article(
    item: dict,
    *,
    aid: str,
    subtopic_id: str,
    quote_para_idx: int = 1,
    quote: str | None = None,
    insight: str = '实验在复杂规划任务上较基线提升 14.2%，但受限于验证器覆盖率。',
) -> dict:
    blocks = item['blocks']
    q_text = quote if quote is not None else blocks[quote_para_idx]['text'][:24]
    return {
        'aid': aid,
        'item_id': item['id'],
        'content_hash': compute_content_hash(item),
        'subtopic_id': subtopic_id,
        'title': item['title'],
        'source_name': item['source_name'],
        'published_at': item['published_at'],
        'article_url': item['url'],
        'quote_para_idx': quote_para_idx,
        'evidence_para_idxs': [quote_para_idx],
        'quote': q_text,
        'insight': insight,
    }


def _make_issue_archive(
    *,
    issue_date: str = '2027-01-03',
    subtopics_map: dict[str, dict],
    top_takeaways: list[dict] | None = None,
    keyword_index: list[dict] | None = None,
) -> dict:
    subtopics = []
    for spec in FIXED_SUBTOPICS:
        sid = spec['id']
        entry = subtopics_map.get(sid) or {}
        subtopics.append({
            'id': sid,
            'name': spec['name'],
            'evolution_summary': entry.get('evolution_summary'),
            'evolution_evidence_refs': entry.get('evolution_evidence_refs', []),
            'articles': entry.get('articles', []),
        })
    return {
        'schema': ISSUE_ARCHIVE_SCHEMA,
        'trial_id': TRIAL_ID,
        'issue_date': issue_date,
        'publication_id': 'synthetic-pub',
        'generated_at': f'{issue_date}T09:40:00+08:00',
        'provenance': make_provenance(code_sha='deadbeef'),
        'subtopics': subtopics,
        'top_takeaways': top_takeaways or [],
        'keyword_index': keyword_index or [],
    }


class LearnMapBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix='learn-map-builder-')
        self.addCleanup(self._tmp.cleanup)
        # Keep repo root 100% free of var/ archive writes during offline unit tests.
        archive_patcher = mock.patch.object(
            builder,
            '_run_archive',
            lambda items, out, report, **kw: report.update(archive='test-skip'),
        )
        archive_patcher.start()
        self.addCleanup(archive_patcher.stop)
        # Resolve macOS /var -> /private/var symlink so O_NOFOLLOW ancestor walking checks real directories.
        self.root = Path(self._tmp.name).resolve()
        self.in_dir = self.root / 'in'
        self.out_dir = self.root / 'site-v11'
        self.arch_dir = self.root / 'learn-map'
        self.enabled_path = self.arch_dir / 'ENABLED'
        self.issue_path = self.arch_dir / 'issues' / 'latest.json'
        self.private_dir = self.root / 'learn-map-private'

    def _write_enabled(self, path: Path | None = None) -> Path:
        target = path or self.enabled_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f'{TRIAL_ID}\n', encoding='utf-8')
        return target

    def _write_issue(self, doc: dict, path: Path | None = None) -> Path:
        target = path or self.issue_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
        return target

    def _build(self, **kwargs) -> dict:
        defaults = dict(
            now=VALID_NOW,
            hot_archive_dir=None,
            brief_archive_dir=None,
            longform_points_archive_dir=None,
            learn_map_issue_path=self.issue_path,
            learn_map_enabled_path=self.enabled_path,
        )
        defaults.update(kwargs)
        return builder.build(self.out_dir, self.in_dir, **defaults)

    def test_valid_issue_projection_meta_keys_and_features_injection(self) -> None:
        art1 = _make_news_item('openai-blog:lm-1')
        _write_envelope(self.in_dir, [art1])
        self._write_enabled()
        rec1 = _make_archive_article(art1, aid='A01', subtopic_id='T1')
        issue_doc = _make_issue_archive(
            subtopics_map={
                'T1': {
                    'evolution_summary': '长链推理模型在复杂规划上提升 14.2%，仍受限验证器覆盖率。',
                    'evolution_evidence_refs': [{'aid': 'A01', 'para_idx': 1}],
                    'articles': [rec1],
                },
            },
            top_takeaways=[{
                'title': '验证器覆盖率决定规划上限',
                'why_now': '复杂规划较基线提升 14.2%，但仍受验证器覆盖率约束。',
                'evidence_refs': [{'aid': 'A01', 'para_idx': 1}],
            }],
            keyword_index=[{
                'keyword': '验证器覆盖率',
                'brief': '限制复杂规划任务持续提升的核心瓶颈。',
                'aids': ['A01'],
            }],
        )
        self._write_issue(issue_doc)

        report = self._build()
        self.assertTrue(report['learn_map']['available'])
        self.assertEqual(report['learn_map']['published_articles'], 1)

        lm_bytes = (self.out_dir / 'data' / 'learn-map.json').read_bytes()
        lm_doc = json.loads(lm_bytes.decode('utf-8'))
        meta = json.loads((self.out_dir / 'data' / 'meta.json').read_text(encoding='utf-8'))

        self.assertEqual(lm_doc['schema'], SITE_DATA_SCHEMA)
        self.assertEqual(lm_doc['publication_id'], meta['publication_id'])
        self.assertEqual(lm_doc['expires_at'], TRIAL_END_ISO)
        self.assertTrue(lm_doc['available'])
        self.assertFalse(lm_doc['expired'])
        self.assertEqual(lm_doc['issue_date'], '2027-01-03')
        self.assertEqual(meta['learn_map_issue_date'], '2027-01-03')
        self.assertEqual(meta['learn_map_digest'], hashlib.sha256(lm_bytes).hexdigest())

        # Only the 2 approved learn_map keys in meta.json.
        lm_meta_keys = sorted(k for k in meta if 'learn_map' in k)
        self.assertEqual(lm_meta_keys, ['learn_map_digest', 'learn_map_issue_date'])

        # <!--FEATURES--> injects features/learn_map.js with content hash.
        index_html = (self.out_dir / 'index.html').read_text(encoding='utf-8')
        self.assertRegex(index_html, r'<script src="features/learn_map\.js\?v=[0-9a-f]{12}"></script>')

    def test_fixture_and_fallback_fixture_never_read_host_default_archive(self) -> None:
        host_enabled = self.root / 'host-default' / 'ENABLED'
        host_issue = self.root / 'host-default' / 'issues' / 'latest.json'
        self._write_enabled(host_enabled)
        self._write_issue({'schema': 'broken-should-not-read'}, host_issue)

        with (
            mock.patch.object(builder, 'LEARN_MAP_ENABLED_PATH', host_enabled),
            mock.patch.object(builder, 'LEARN_MAP_LATEST_PATH', host_issue),
            mock.patch.object(lm_generate, 'read_regular_file_nofollow', wraps=lm_generate.read_regular_file_nofollow) as spy_read,
        ):
            # Case 1: explicit use_fixture=True with default args
            out1 = self.root / 'out-use-fixture'
            rep1 = builder.build(
                out1,
                self.in_dir,
                now=VALID_NOW,
                use_fixture=True,
                hot_archive_dir=None,
                brief_archive_dir=None,
                longform_points_archive_dir=None,
                learn_map_issue_path=host_issue,
                learn_map_enabled_path=host_enabled,
            )
            self.assertFalse(rep1['learn_map']['available'])
            self.assertEqual(rep1['learn_map']['reason'], 'disabled')
            self.assertEqual(spy_read.call_count, 0)

            # Case 2: fallback_fixture=True (empty in_dir) with default args
            empty_in = self.root / 'empty-in'
            empty_in.mkdir()
            out2 = self.root / 'out-fallback-fixture'
            rep2 = builder.build(
                out2,
                empty_in,
                now=VALID_NOW,
                use_fixture=False,
                hot_archive_dir=None,
                brief_archive_dir=None,
                longform_points_archive_dir=None,
                learn_map_issue_path=host_issue,
                learn_map_enabled_path=host_enabled,
            )
            self.assertTrue(rep2['fallback_fixture'])
            self.assertFalse(rep2['learn_map']['available'])
            self.assertEqual(rep2['learn_map']['reason'], 'disabled')
            self.assertEqual(spy_read.call_count, 0)

    def test_merged_json_folded_article_is_retained_in_projection(self) -> None:
        # Two distinct sources sharing canonical URL AND exact title in the same channel -> fold() creates merged.json.
        shared_url = 'https://openai.com/index/shared-fold-story'
        shared_title = '多智能体工作流推理优化发布'
        primary = _make_news_item(
            'openai-blog:fold-main',
            source_id='openai-blog',
            source_name='OpenAI 官方博客',
            title=shared_title,
            url=shared_url,
            published_at='2027-01-02T09:00:00+08:00',
        )
        folded = _make_news_item(
            'qwen-blog:fold-dup',
            source_id='qwen-blog',
            source_name='通义千问博客',
            title=shared_title,
            url=shared_url,
            published_at='2027-01-02T08:00:00+08:00',
            blocks=[
                {'type': 'p', 'text': '这篇解读对比了多智能体在长上下文中的路由开销。'},
                {'type': 'p', 'text': '实测路由缓存使平均延迟降低 22%，但并发写冲突仍需锁保护。'},
            ],
        )
        _write_envelope(self.in_dir, [primary, folded])
        self._write_enabled()

        # First run a dry build or check which one gets folded; put BOTH or specifically the folded one!
        # Let's build once without issue to confirm which ID lands in merged.json.
        pre_out = self.root / 'pre-check'
        builder.build(
            pre_out,
            self.in_dir,
            now=VALID_NOW,
            hot_archive_dir=None,
            brief_archive_dir=None,
            longform_points_archive_dir=None,
            learn_map_issue_path=None,
            learn_map_enabled_path=None,
        )
        merged_path = pre_out / 'data' / 'channel' / 'tools' / 'merged.json'
        self.assertTrue(merged_path.is_file(), 'expected channel/tools/merged.json to be produced')
        merged_items = json.loads(merged_path.read_text(encoding='utf-8'))['items']
        self.assertEqual(len(merged_items), 1)
        folded_item = merged_items[0]

        rec_folded = _make_archive_article(
            folded_item,
            aid='A01',
            subtopic_id='T2',
            quote_para_idx=1,
            insight=folded_item['blocks'][1]['text'],
        )
        self._write_issue(_make_issue_archive(subtopics_map={'T2': {'articles': [rec_folded]}}))

        report = self._build()
        self.assertTrue(report['learn_map']['available'])
        self.assertEqual(report['learn_map']['published_articles'], 1)
        lm_doc = json.loads((self.out_dir / 'data' / 'learn-map.json').read_text(encoding='utf-8'))
        t2 = next(s for s in lm_doc['issue']['subtopics'] if s['id'] == 'T2')
        self.assertEqual([a['item_id'] for a in t2['articles']], [folded_item['id']])

    def test_retraction_hash_change_url_change_cascade_and_zero_surviving_empty_shell(self) -> None:
        art1 = _make_news_item(
            'openai-blog:a1',
            title='主题一长文分析',
            url='https://openai.com/index/a1',
            blocks=[
                {'type': 'p', 'text': '基础模型推理链条设计细节。'},
                {'type': 'p', 'text': '基准显示吞吐量提升 18%，但内存占用同步上升。'},
            ],
        )
        art2 = _make_news_item(
            'qwen-blog:a2',
            source_id='qwen-blog',
            source_name='通义千问博客',
            title='主题二上下文工程实践',
            url='https://qwenlm.github.io/blog/a2',
            blocks=[
                {'type': 'p', 'text': '智能体上下文裁剪与工具沙箱隔离经验。'},
                {'type': 'p', 'text': '采用确定性分块后错误率下降 31%，且无需额外模型微调。'},
            ],
        )
        rec1 = _make_archive_article(
            art1, aid='A01', subtopic_id='T1', quote_para_idx=1,
            insight='基准显示吞吐量提升 18%，但内存占用同步上升。',
        )
        rec2 = _make_archive_article(
            art2, aid='A02', subtopic_id='T2', quote_para_idx=1,
            insight='采用确定性分块后错误率下降 31%，且无需额外模型微调。',
        )
        issue_doc = _make_issue_archive(
            subtopics_map={
                'T1': {
                    'evolution_summary': '吞吐量提升 18% 同时伴随内存占用上升。',
                    'evolution_evidence_refs': [{'aid': 'A01', 'para_idx': 1}],
                    'articles': [rec1],
                },
                'T2': {
                    'evolution_summary': '确定性分块使错误率下降 31%。',
                    'evolution_evidence_refs': [{'aid': 'A02', 'para_idx': 1}],
                    'articles': [rec2],
                },
            },
            top_takeaways=[
                {
                    'title': '吞吐量提升伴随内存上升',
                    'why_now': '吞吐量提升 18% 且内存占用上升。',
                    'evidence_refs': [{'aid': 'A01', 'para_idx': 1}],
                },
                {
                    'title': '确定性分块降低错误率',
                    'why_now': '确定性分块将错误率降低 31%。',
                    'evidence_refs': [{'aid': 'A02', 'para_idx': 1}],
                },
            ],
            keyword_index=[
                {'keyword': '吞吐量', 'brief': '基准显示吞吐量提升 18%。', 'aids': ['A01']},
                {'keyword': '确定性分块', 'brief': '确定性分块降低错误率 31%。', 'aids': ['A02']},
            ],
        )
        self._write_enabled()
        self._write_issue(issue_doc)

        # 1) Retract art1: A01 dropped, A02 keeps aid='A02' (no renumber), A01-dependent evo/takeaway/kw revoked.
        _write_envelope(self.in_dir, [art2])
        self._build()
        lm_retract = json.loads((self.out_dir / 'data' / 'learn-map.json').read_text(encoding='utf-8'))
        self.assertTrue(lm_retract['available'])
        t1 = next(s for s in lm_retract['issue']['subtopics'] if s['id'] == 'T1')
        t2 = next(s for s in lm_retract['issue']['subtopics'] if s['id'] == 'T2')
        self.assertEqual(t1['articles'], [])
        self.assertIsNone(t1['evolution_summary'])
        self.assertEqual([a['aid'] for a in t2['articles']], ['A02'])
        self.assertIsNotNone(t2['evolution_summary'])
        self.assertEqual(len(lm_retract['issue']['top_takeaways']), 1)
        self.assertEqual(lm_retract['issue']['top_takeaways'][0]['evidence_aids'], ['A02'])
        self.assertEqual([k['keyword'] for k in lm_retract['issue']['keyword_index']], ['确定性分块'])

        # 2) Modify art1 content hash (change paragraph text) while keeping art2 intact -> A01 still dropped.
        art1_mut_hash = _make_news_item(
            'openai-blog:a1',
            title='主题一长文分析',
            url='https://openai.com/index/a1',
            blocks=[
                {'type': 'p', 'text': '基础模型推理链条设计细节（已修订）。'},
                {'type': 'p', 'text': '基准显示吞吐量提升 18%，但内存占用同步上升。'},
            ],
        )
        _write_envelope(self.in_dir, [art1_mut_hash, art2])
        self._build()
        lm_hash = json.loads((self.out_dir / 'data' / 'learn-map.json').read_text(encoding='utf-8'))
        t1_h = next(s for s in lm_hash['issue']['subtopics'] if s['id'] == 'T1')
        self.assertEqual(t1_h['articles'], [])

        # 3) Modify art1 URL -> A01 still dropped.
        art1_mut_url = _make_news_item(
            'openai-blog:a1',
            title='主题一长文分析',
            url='https://openai.com/index/a1-changed',
            blocks=art1['blocks'],
        )
        _write_envelope(self.in_dir, [art1_mut_url, art2])
        self._build()
        lm_url = json.loads((self.out_dir / 'data' / 'learn-map.json').read_text(encoding='utf-8'))
        t1_u = next(s for s in lm_url['issue']['subtopics'] if s['id'] == 'T1')
        self.assertEqual(t1_u['articles'], [])

        # 4) Drop art2 as well -> 0 surviving articles -> entire issue degrades to valid empty shell.
        art3_other = _make_news_item('openai-blog:other', url='https://openai.com/index/other')
        _write_envelope(self.in_dir, [art3_other])
        rep_zero = self._build()
        self.assertFalse(rep_zero['learn_map']['available'])
        self.assertEqual(rep_zero['learn_map']['reason'], 'no_surviving_articles')
        lm_zero_bytes = (self.out_dir / 'data' / 'learn-map.json').read_bytes()
        lm_zero = json.loads(lm_zero_bytes.decode('utf-8'))
        meta_zero = json.loads((self.out_dir / 'data' / 'meta.json').read_text(encoding='utf-8'))
        self.assertFalse(lm_zero['available'])
        self.assertIsNone(lm_zero['issue'])
        self.assertIsNone(meta_zero['learn_map_issue_date'])
        self.assertEqual(meta_zero['learn_map_digest'], hashlib.sha256(lm_zero_bytes).hexdigest())

    def test_missing_or_symlink_enabled_emits_empty_shell_without_reading_latest(self) -> None:
        art1 = _make_news_item('openai-blog:lm-en')
        _write_envelope(self.in_dir, [art1])
        self._write_issue({'invalid': True})

        with mock.patch.object(lm_generate, 'read_regular_file_nofollow', wraps=lm_generate.read_regular_file_nofollow) as spy_read:
            # Missing ENABLED
            rep_missing = self._build(learn_map_enabled_path=self.root / 'no-such-ENABLED')
            self.assertFalse(rep_missing['learn_map']['available'])
            self.assertEqual(rep_missing['learn_map']['reason'], 'disabled')
            # Must not attempt to read latest.json!
            called_paths = [Path(c.args[0]) for c in spy_read.call_args_list]
            self.assertNotIn(self.issue_path, called_paths)

            spy_read.reset_mock()
            # Symlinked ENABLED
            real_en = self._write_enabled(self.root / 'real-ENABLED')
            sym_en = self.root / 'sym-ENABLED'
            sym_en.symlink_to(real_en)
            rep_sym = self._build(learn_map_enabled_path=sym_en)
            self.assertFalse(rep_sym['learn_map']['available'])
            self.assertEqual(rep_sym['learn_map']['reason'], 'disabled')
            called_paths_sym = [Path(c.args[0]) for c in spy_read.call_args_list]
            self.assertNotIn(self.issue_path, called_paths_sym)

    def test_now_timezone_required_and_exact_cutoff_boundaries(self) -> None:
        art1 = _make_news_item('openai-blog:lm-tz', published_at='2027-01-09T08:00:00+08:00')
        _write_envelope(self.in_dir, [art1])
        self._write_enabled()
        rec1 = _make_archive_article(art1, aid='A01', subtopic_id='T1')
        self._write_issue(_make_issue_archive(issue_date='2027-01-09', subtopics_map={'T1': {'articles': [rec1]}}))

        # CLI --now without timezone must exit non-zero (argparse error = 2).
        with self.assertRaises(SystemExit) as cm:
            builder.main(['--out', str(self.out_dir), '--in', str(self.in_dir), '--now', '2027-01-10T23:59:59'])
        self.assertNotEqual(cm.exception.code, 0)

        # Direct build() with naive datetime must raise ValueError.
        with self.assertRaises(ValueError):
            self._build(now=datetime(2027, 1, 10, 23, 59, 59))

        # 1 second before cutoff (Beijing) -> available=True, expired=False
        rep_before = self._build(now=datetime(2027, 1, 10, 23, 59, 59, tzinfo=BEIJING))
        self.assertTrue(rep_before['learn_map']['available'])
        self.assertFalse(rep_before['learn_map']['expired'])

        # 1 second before cutoff (UTC equivalent: 2027-01-10T15:59:59Z) -> available=True
        rep_utc_before = self._build(now=datetime(2027, 1, 10, 15, 59, 59, tzinfo=timezone.utc))
        self.assertTrue(rep_utc_before['learn_map']['available'])
        self.assertFalse(rep_utc_before['learn_map']['expired'])

        # Exact cutoff (Beijing 2027-01-11T00:00:00+08:00) -> expired=True, available=False
        rep_exact = self._build(now=datetime(2027, 1, 11, 0, 0, 0, tzinfo=BEIJING))
        self.assertFalse(rep_exact['learn_map']['available'])
        self.assertTrue(rep_exact['learn_map']['expired'])
        meta_exp = json.loads((self.out_dir / 'data' / 'meta.json').read_text(encoding='utf-8'))
        self.assertIsNone(meta_exp['learn_map_issue_date'])
        self.assertTrue(meta_exp['learn_map_digest'])

        # Exact cutoff (UTC equivalent: 2027-01-10T16:00:00Z) -> expired=True, available=False
        rep_utc_exact = self._build(now=datetime(2027, 1, 10, 16, 0, 0, tzinfo=timezone.utc))
        self.assertFalse(rep_utc_exact['learn_map']['available'])
        self.assertTrue(rep_utc_exact['learn_map']['expired'])

    def test_private_dir_canary_zero_leak_and_zero_digest_impact(self) -> None:
        art1 = _make_news_item('openai-blog:lm-priv')
        _write_envelope(self.in_dir, [art1])
        self._write_enabled()
        rec1 = _make_archive_article(art1, aid='A01', subtopic_id='T1')
        self._write_issue(_make_issue_archive(subtopics_map={'T1': {'articles': [rec1]}}))

        canary = 'PRIVATE_WAR_ROOM_CANARY_991122'
        self.private_dir.mkdir(parents=True, exist_ok=True)
        (self.private_dir / '2027-01-03.json').write_text(
            json.dumps({'suggestions': [{'title': canary}]}),
            encoding='utf-8',
        )

        self._build()
        meta_1 = json.loads((self.out_dir / 'data' / 'meta.json').read_text(encoding='utf-8'))
        lm_bytes_1 = (self.out_dir / 'data' / 'learn-map.json').read_bytes()

        # Verify zero occurrence of private canary across the ENTIRE generated site tree.
        for path in self.out_dir.rglob('*'):
            if path.is_file():
                self.assertNotIn(canary.encode('utf-8'), path.read_bytes(), f'canary leaked in {path}')

        # Mutate private dir and rebuild at identical clock -> identical digest & learn-map.json bytes.
        (self.private_dir / '2027-01-03.json').write_text(
            json.dumps({'suggestions': [{'title': canary + '_UPDATED'}]}),
            encoding='utf-8',
        )
        self._build()
        meta_2 = json.loads((self.out_dir / 'data' / 'meta.json').read_text(encoding='utf-8'))
        lm_bytes_2 = (self.out_dir / 'data' / 'learn-map.json').read_bytes()
        self.assertEqual(lm_bytes_1, lm_bytes_2)
        self.assertEqual(meta_1['learn_map_digest'], meta_2['learn_map_digest'])
        self.assertEqual(meta_1['publication_id'], meta_2['publication_id'])

    def test_atomic_temp_tree_and_honest_write_failure_preserves_existing_out(self) -> None:
        art1 = _make_news_item('openai-blog:lm-atom')
        _write_envelope(self.in_dir, [art1])
        self._write_enabled()
        rec1 = _make_archive_article(art1, aid='A01', subtopic_id='T1')
        self._write_issue(_make_issue_archive(subtopics_map={'T1': {'articles': [rec1]}}))

        # 1) Verify data_dir passed to write_learn_map_site_data is inside tmp build tree (PR #297 N6), NOT out_dir.
        seen_data_dirs: list[Path] = []
        orig_fn = lm_generate.write_learn_map_site_data

        def _spy_write(data_dir, *args, **kwargs):
            seen_data_dirs.append(Path(data_dir))
            return orig_fn(data_dir, *args, **kwargs)

        with mock.patch.object(lm_generate, 'write_learn_map_site_data', side_effect=_spy_write):
            self._build()

        self.assertEqual(len(seen_data_dirs), 1)
        self.assertNotEqual(seen_data_dirs[0].resolve(), (self.out_dir / 'data').resolve())
        self.assertIn('.tmp-', seen_data_dirs[0].parent.name)

        prev_meta_bytes = (self.out_dir / 'data' / 'meta.json').read_bytes()
        prev_lm_bytes = (self.out_dir / 'data' / 'learn-map.json').read_bytes()

        # 2) Disk write failure in write_learn_map_site_data propagates honestly and preserves previous out_dir.
        with mock.patch.object(lm_generate, 'write_learn_map_site_data', side_effect=OSError('simulated disk full')):
            with self.assertRaises(OSError):
                self._build()

        self.assertEqual((self.out_dir / 'data' / 'meta.json').read_bytes(), prev_meta_bytes)
        self.assertEqual((self.out_dir / 'data' / 'learn-map.json').read_bytes(), prev_lm_bytes)


if __name__ == '__main__':
    unittest.main()
