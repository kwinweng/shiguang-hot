"""PR-0 contract & synthetic red-team fixture integrity tests for v4.0."""
from __future__ import annotations

import json
import re
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import get_args
from urllib.parse import urlsplit

from rebang.chinese_news import site_item
from rebang.contract import schema, types as contract_types
from rebang.site import events
from tools import lint_repo_rules as linter

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_DOC = ROOT / 'docs' / 'v4-contract.md'
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'v4_synthetic'

EXPECTED_FIXTURES = (
    'f1_stale_unverified_time.json',
    'f2_source_cap_and_curated.json',
    'f3_rhythm_read_boundaries.json',
    'f4_brief_four_states.json',
    'f6_round_and_literal_mentions.json',
    'f7_shadow_guard.json',
    'f8_source_audit_30d.json',
)

FORBIDDEN_LOCAL_PATH_PATTERNS = (
    '/Users/',
    '/Volumes/',
    'chat-scratch',
    'agy-sessions',
)

ALLOWED_SYNTHETIC_HOSTS = frozenset(('example.test', 'www.youtube-nocookie.com'))


def _load_fixture(name: str) -> dict:
    path = FIXTURE_DIR / name
    return json.loads(path.read_text(encoding='utf-8'))


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _item_text(item: dict) -> str:
    parts = [item.get('title') or '', item.get('summary') or '', item.get('body') or '']
    tr = item.get('translation') or {}
    if isinstance(tr, dict):
        parts.extend([tr.get('title') or '', tr.get('summary') or '', tr.get('body') or ''])
    return '\n'.join(parts)


class V4ContractDocTests(unittest.TestCase):
    def test_contract_doc_exists_and_has_no_local_paths_or_broken_links(self):
        self.assertTrue(CONTRACT_DOC.is_file(), 'docs/v4-contract.md must exist')
        text = CONTRACT_DOC.read_text(encoding='utf-8')
        for forbidden in FORBIDDEN_LOCAL_PATH_PATTERNS:
            self.assertNotIn(forbidden, text, f'docs/v4-contract.md must not contain {forbidden!r}')
        # Verify every relative markdown link in docs/v4-contract.md resolves on disk.
        for target in linter.MARKDOWN_LINK_RE.findall(text):
            if '://' in target or target.startswith(('mailto:', '/')):
                continue
            resolved = (CONTRACT_DOC.parent / target).resolve()
            self.assertTrue(resolved.exists(), f'broken relative link in docs/v4-contract.md: {target}')
        # Verify every fixture file is indexed in docs/v4-contract.md.
        for name in EXPECTED_FIXTURES:
            self.assertIn(name, text, f'docs/v4-contract.md should index {name}')

    def test_contract_doc_locks_all_required_lanes_and_invariants(self):
        text = CONTRACT_DOC.read_text(encoding='utf-8')
        required_terms = (
            'time_kind',
            'published',
            'first_seen',
            '≤6/30',
            'curated',
            'schema.py',
            'rhythm-read/all/page-',
            'list_meta.rhythm',
            '站内读',
            '仅预览 · 去原文',
            '本期已下架 · 打开原文',
            '暂时没连上 · 重试',
            'bloggers.json',
            'platforms',
            'id-index.json',
            'L2b',
            'data/round.json',
            '同样提到',
            'lookbehind',
            'T1',
            'T2',
            'T3',
            'site-v11/data/',
            'events.py',
            ':40–:55',
            'brief.jsonl',
            'DeepSeek',
            '180K',
        )
        for term in required_terms:
            self.assertIn(term, text, f'docs/v4-contract.md missing required contract term {term!r}')


class V4SyntheticFixturesTests(unittest.TestCase):
    def test_all_expected_fixtures_exist_and_are_sanitized(self):
        actual = sorted(p.name for p in FIXTURE_DIR.glob('*.json'))
        self.assertEqual(actual, sorted(EXPECTED_FIXTURES))
        for name in EXPECTED_FIXTURES:
            raw = (FIXTURE_DIR / name).read_text(encoding='utf-8')
            for forbidden in FORBIDDEN_LOCAL_PATH_PATTERNS:
                self.assertNotIn(forbidden, raw, f'{name} must not leak local path token {forbidden!r}')
            for label, pattern in linter.SECRET_CONTENT_PATTERNS:
                self.assertIsNone(pattern.search(raw), f'{name} matched secret pattern {label}')
            doc = json.loads(raw)
            self.assertEqual(doc.get('schema'), 'rebang.v4-fixture/1')
            self.assertTrue(doc.get('fixture_id'))
            self.assertTrue(doc.get('target_lane'))

            envelope = doc.get('envelope') or doc.get('items_envelope')
            if envelope is not None:
                self.assertEqual(
                    schema.validate_items_envelope(envelope),
                    [],
                    f'{name} envelope failed rebang.items/1 contract validation',
                )
                now = _parse_iso(doc['now'])
                for item in envelope['items']:
                    host = (urlsplit(item['url']).hostname or '').lower()
                    self.assertIn(host, ALLOWED_SYNTHETIC_HOSTS, f'{name} item {item["id"]} uses non-synthetic host {host!r}')
                    public = site_item(item, now=now)
                    self.assertIsNotNone(
                        public,
                        f'{name} item {item["id"]} must pass Chinese publication gate site_item()',
                    )

    def test_f1_stale_unverified_time_boundaries(self):
        doc = _load_fixture('f1_stale_unverified_time.json')
        self.assertEqual(doc['fixture_id'], 'F1')
        now = _parse_iso(doc['now'])
        items_by_id = {item['id']: item for item in doc['envelope']['items']}
        expected = doc['expected']
        self.assertEqual(expected['allowed_time_kinds'], ['published', 'first_seen'])
        self.assertIn('fetched', expected['forbidden_time_kinds'])
        self.assertEqual(expected['header_refresh_label'], '站点更新')
        self.assertEqual(expected['first_seen_label'], '收录')
        self.assertEqual(set(expected['items']), set(items_by_id))

        stale = items_by_id['meituan-tech:f1-stale-unverified']
        self.assertIs(stale.get('published_at_verified'), False)
        self.assertLess(_parse_iso(stale['published_at']), now - timedelta(days=30))
        self.assertGreater(_parse_iso(stale['fetched_at']), now - timedelta(hours=1))

        future = items_by_id['qwen-blog:f1-future-clock-skew']
        self.assertIs(future.get('published_at_verified'), True)
        self.assertGreater(_parse_iso(future['published_at']), now)
        self.assertEqual(expected['items'][future['id']]['time_kind'], 'first_seen')

        missing = items_by_id['qwen-blog:f1-missing-verified-flag']
        self.assertNotIn('published_at_verified', missing)
        self.assertEqual(expected['items'][missing['id']]['time_kind'], 'first_seen')

    def test_f2_source_cap_and_curated_boundaries(self):
        doc = _load_fixture('f2_source_cap_and_curated.json')
        self.assertEqual(doc['fixture_id'], 'F2')
        now = _parse_iso(doc['now'])
        policy = doc['channel_policy']
        self.assertEqual(policy['page_size'], 30)
        self.assertEqual(policy['page1_source_cap'], 6)
        self.assertEqual(policy['curated_window_days'], 14)

        items = doc['envelope']['items']
        self.assertEqual(len(items), doc['expected']['total_items'])
        self.assertTrue(all(item['channel'] == 'finance' for item in items))
        wscn = [item for item in items if item['source_id'] == 'wallstreetcn']
        self.assertEqual(len(wscn), 29)

        items_by_id = {item['id']: item for item in items}
        window = timedelta(days=policy['curated_window_days'])
        for cid in doc['expected']['curated_guaranteed_on_page1_ids']:
            item = items_by_id[cid]
            self.assertIn(item['source_id'], policy['curated_sources'])
            self.assertLessEqual(now - _parse_iso(item['published_at']), window)
        for cid in doc['expected']['curated_not_guaranteed_ids']:
            item = items_by_id[cid]
            self.assertIn(item['source_id'], policy['curated_sources'])
            self.assertGreater(now - _parse_iso(item['published_at']), window)

        cases = doc['schema_validation_cases']
        self.assertGreaterEqual(len(cases['valid_channel_fields']), 1)
        self.assertGreaterEqual(len(cases['invalid_channel_fields']), 4)
        self.assertGreaterEqual(len(cases['invalid_source_fields']), 2)

    def test_f3_rhythm_read_30_31_and_800_801_boundaries(self):
        doc = _load_fixture('f3_rhythm_read_boundaries.json')
        self.assertEqual(doc['fixture_id'], 'F3')
        contract = doc['rhythm_contract']
        self.assertEqual(contract['page_size'], 30)
        self.assertEqual(contract['read_long_post_threshold'], 800)
        self.assertEqual(contract['default_ui_label'], '已加载的精读')
        self.assertTrue(contract['id_index_must_not_reference_rhythm_read'])

        items = doc['envelope']['items']
        items_by_id = {item['id']: item for item in items}
        rhythm_by_id = doc['expected']['rhythm_by_id']
        self.assertEqual(set(items_by_id), set(rhythm_by_id))
        self.assertEqual(sum(1 for r in rhythm_by_id.values() if r == 'read'), 31)
        self.assertEqual(sum(1 for r in rhythm_by_id.values() if r == 'quick'), 2)
        self.assertEqual(sum(1 for r in rhythm_by_id.values() if r == 'video'), 1)
        self.assertIn(doc['expected']['page2_deep_item_id'], items_by_id)

        for item_id, spec in doc['expected']['boundary_lengths'].items():
            item = items_by_id[item_id]
            visible_len = len(item['title'].strip() + item['body'].strip())
            self.assertEqual(visible_len, spec['chars'], f'{item_id} must have exact length {spec["chars"]}')
            self.assertEqual(rhythm_by_id[item_id], spec['rhythm'])

    def test_f4_brief_four_states_structure(self):
        doc = _load_fixture('f4_brief_four_states.json')
        self.assertEqual(doc['fixture_id'], 'F4')
        self.assertEqual(
            doc['four_states_copy'],
            {
                'in_site': '站内读',
                'preview_only': '仅预览 · 去原文',
                'off_shelf': '本期已下架 · 打开原文',
                'network_error': '暂时没连上 · 重试',
            },
        )
        self.assertEqual(doc['brief_index']['schema'], 'rebang.brief-index/1')
        self.assertEqual(doc['brief_doc']['schema'], 'rebang.brief/1')

        brief_blogger_ids = {
            row['item_id']
            for group in doc['brief_doc']['groups']
            for row in group['items']
        }
        brief_channel_ids = {row['item_id'] for row in doc['brief_doc']['channels']}
        all_brief_ids = brief_blogger_ids | brief_channel_ids
        self.assertEqual(all_brief_ids, set(doc['expected_item_states']))

        id_index = doc['id_index']
        self.assertNotIn('bloggers.json', set(id_index.values()))
        envelope_ids = {item['id'] for item in doc['items_envelope']['items']}
        self.assertEqual(set(id_index), envelope_ids)

        for item_id, exp in doc['expected_item_states'].items():
            if exp['state'] in ('in_site', 'preview_only'):
                self.assertIn(item_id, id_index)
            elif exp['state'] == 'off_shelf':
                self.assertNotIn(item_id, id_index)
            self.assertEqual(exp['copy'], doc['four_states_copy'][exp['state']])

        preview_item = next(
            item for item in doc['items_envelope']['items'] if item['id'] == 'blog-codingnow:f4-preview-1'
        )
        self.assertEqual(preview_item['blogger']['handle'], 'codingnow')
        self.assertEqual(preview_item.get('body'), '')
        self.assertEqual(preview_item.get('blocks'), [])

        surfaces = {case['entry_surface'] for case in doc['network_error_cases']}
        self.assertEqual(surfaces, {'brief_channel_row', 'brief_blogger_row', 'favorites', 'recent_viewed'})
        for case in doc['network_error_cases']:
            self.assertEqual(case['expected_state'], 'network_error')
            self.assertEqual(case['expected_copy'], '暂时没连上 · 重试')
            self.assertEqual(case['must_not_match_copy'], '本期已下架 · 打开原文')

    def test_f6_round_and_literal_mention_cases(self):
        doc = _load_fixture('f6_round_and_literal_mentions.json')
        self.assertEqual(doc['fixture_id'], 'F6')
        items = doc['envelope']['items']
        items_by_id = {item['id']: item for item in items}

        channels = {item['channel'] for item in items if item['kind'] == 'news'}
        blogger_platforms = {item['blogger']['platform'] for item in items if item['kind'] == 'post'}
        self.assertGreaterEqual(len(channels), 3)
        self.assertGreaterEqual(len(blogger_platforms), 3)

        rc = doc['round_contract']
        self.assertEqual(rc['schema'], 'rebang.round/1')
        self.assertEqual(rc['max_items'], 5)
        self.assertEqual(rc['done_label'], '本轮已看完')
        self.assertTrue(rc['must_not_mark_main_stream_read'])

        lm = doc['literal_mention_cases']
        self.assertEqual(lm['ui_label'], '同样提到')
        self.assertTrue(lm['must_not_fold_original_stream'])
        self.assertTrue(lm['forbid_regex_lookbehind'])

        for pair in lm['positive_pairs']:
            self.assertTrue(pair['expected_match'])
            token = pair['token']
            self.assertIn(token, _item_text(items_by_id[pair['left_id']]))
            self.assertIn(token, _item_text(items_by_id[pair['right_id']]))

        tokens_neg = {pair['token'] for pair in lm['negative_pairs']}
        self.assertIn('SpaceX', tokens_neg)
        for pair in lm['negative_pairs']:
            self.assertFalse(pair['expected_match'])
            self.assertIn(pair['left_id'], items_by_id)
            self.assertIn(pair['right_id'], items_by_id)
        # Verify K3.20 boundary item contains K3.20 and not standalone K3.2.
        k320_text = _item_text(items_by_id['ifanr:f6-k320-substring'])
        self.assertIn('K3.20', k320_text)
        self.assertIsNone(re.search(r'(?:^|[^A-Za-z0-9_.])K3\.2(?:$|[^A-Za-z0-9_.])', k320_text))

    def test_f7_shadow_guard_and_events_baseline(self):
        doc = _load_fixture('f7_shadow_guard.json')
        self.assertEqual(doc['fixture_id'], 'F7')
        policy = doc['policy']
        self.assertEqual(policy['allowed_window_minutes']['start'], 40)
        self.assertEqual(policy['allowed_window_minutes']['end'], 55)
        self.assertEqual(policy['max_calls'], 4)
        self.assertEqual(policy['max_total_tokens'], 180000)
        self.assertFalse(policy['allow_deepseek_fallback'])
        self.assertEqual(policy['rollback_policy'], 'stop_and_keep_files')

        for case in doc['window_cases']:
            dt = _parse_iso(case['timestamp'])
            in_window = 40 <= dt.minute <= 55 and not (dt.minute == 55 and dt.second > 0)
            self.assertEqual(in_window, case['expected_allow'], f'window case mismatch: {case}')
            self.assertEqual(case['expected_exit_code'], 0)

        self.assertGreaterEqual(len(doc['downgrade_precheck_cases']), 3)
        for case in doc['baseline_events_cases']:
            key = events.event_key(case['headline'])
            if case['expected_rule_baseline_covered']:
                self.assertIsNotNone(key, f'events.event_key should cover {case["headline"]!r}')
                self.assertEqual(key[0], case['expected_event_kind'])
            else:
                self.assertIsNone(key, f'events.event_key should abstain on {case["headline"]!r}')

    def test_f8_source_audit_30d_structure(self):
        doc = _load_fixture('f8_source_audit_30d.json')
        self.assertEqual(doc['fixture_id'], 'F8')
        self.assertEqual(doc['window_days'], 30)
        self.assertEqual(doc['stale_alert_days'], 7)
        self.assertFalse(doc['mutates_config'])

        stats = doc['daily_archive_stats']
        self.assertEqual(len(stats), 30)
        dates = [date.fromisoformat(row['date']) for row in stats]
        for prev, curr in zip(dates, dates[1:]):
            self.assertEqual((curr - prev).days, 1)

        snap = doc['health_snapshot']
        self.assertEqual(snap['schema'], schema.HEALTH_SCHEMA)
        valid_statuses = set(get_args(contract_types.HealthStatus))
        configured_sources = {
            s['id']
            for ch in schema.load_channels()['channels']
            for s in ch['sources']
        }
        snap_ids = set()
        for row in snap['sources']:
            self.assertIn(row['id'], configured_sources)
            self.assertIn(row['status'], valid_statuses)
            snap_ids.add(row['id'])

        tiers = doc['expected']['tiers']
        partition = [sid for group in tiers.values() for sid in group]
        self.assertEqual(len(partition), len(set(partition)), 'T1/T2/T3/disabled must be disjoint')
        self.assertEqual(set(partition), snap_ids)
        self.assertEqual(set(doc['source_metadata']), snap_ids)
        for row in stats:
            self.assertEqual(set(row['sources']), snap_ids)
        self.assertTrue(set(doc['expected']['t3_removal_candidates']).issubset(set(tiers['T3'])))
        self.assertTrue(set(doc['expected']['curated_protected_from_t3']).issubset(set(tiers['T1'])))


if __name__ == '__main__':
    unittest.main()
