"""离线单测：L4-Audit 0-Token 月度源价值审计（rebang.audit）。"""
from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from rebang.audit import (
    AUDIT_SCHEMA,
    DEFAULT_BLOGGERS_PATH,
    DEFAULT_CHANNELS_PATH,
    audit_sources,
    classify_source_tier,
    render_markdown,
    write_audit_reports,
)
from rebang.audit.__main__ import main as audit_cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path


def _synthetic_configs(tmp_path: Path) -> tuple[Path, Path]:
    channels = {
        'schema': 'rebang.channels/1',
        'channels': [
            {
                'slug': 'current',
                'name': '时事',
                'order': 1,
                'sources': [
                    {'id': 'bbc-world', 'name': 'BBC World', 'type': 'feed', 'url': 'https://example.test/bbc.xml'},
                    {'id': 'anthropic-official', 'name': 'Anthropic', 'type': 'page', 'adapter': 'sitemap',
                     'url': 'https://example.test/sitemap.xml'},
                    {'id': 'guardian-world', 'name': '卫报 World', 'type': 'feed',
                     'url': 'https://example.test/guardian.xml', 'enabled': False},
                ],
            },
        ],
    }
    bloggers = {
        'schema': 'rebang.bloggers/1',
        'platforms': [
            {
                'id': 'blog',
                'name': '博客',
                'method': 'official-feed',
                'login': False,
                'accounts': [
                    {'handle': 'ruanyifeng', 'name': '阮一峰'},
                    {'handle': 'quietblog', 'name': '低频博客'},
                ],
            },
            {
                'id': 'youtube',
                'name': 'YouTube',
                'method': 'public-channel-feed',
                'login': False,
                'accounts': [
                    {'handle': 'UC001', 'name': 'Tech Channel'},
                ],
            },
            {
                'id': 'telegram',
                'name': '电报',
                'method': 'public-telegram-channel',
                'login': False,
                'accounts': [
                    {'handle': 'tnews365', 'name': '竹新社'},
                ],
            },
            {
                'id': 'x',
                'name': 'X',
                'method': 'existing-public-reader',
                'login': False,
                'accounts': [
                    {'handle': 'karpathy', 'name': 'Andrej Karpathy'},
                ],
            },
            {
                'id': 'jike',
                'name': '即刻',
                'method': 'public-rsshub-no-login',
                'login': False,
                'accounts': [
                    {'handle': 'jike-u1', 'name': '即刻博主甲'},
                ],
            },
            {
                'id': 'weibo',
                'name': '微博',
                'method': 'weibo-ajax-secondary-account-cookie',
                'login': True,
                'accounts': [
                    {'handle': 'wb-valued', 'name': '高价值微博'},
                    {'handle': 'wb-zeroref', 'name': '零引用微博'},
                    {'handle': 'wb-dead', 'name': '失效微博'},
                ],
            },
            {
                'id': 'wechat',
                'name': '公众号',
                'method': 'weread-secondary-account-qr',
                'login': True,
                'accounts': [
                    {
                        'handle': 'mactalk-rss',
                        'name': 'MacTalk',
                        'method': 'wechat2rss-public-feed',
                        'login': False,
                        'feed': 'https://example.test/mactalk.xml',
                    },
                    {
                        'handle': 'weread-only',
                        'name': '微信读书独享号',
                        'book_id': 'MP_WXS_0001',
                    },
                ],
            },
        ],
    }
    return _write_json(tmp_path / 'channels.json', channels), _write_json(tmp_path / 'bloggers.json', bloggers)


def _archive_day(date_str: str, items: list[dict]) -> dict:
    return {
        'schema': 'rebang.archive-day/1',
        'date': date_str,
        'timezone': 'Asia/Shanghai',
        'items': [
            {'id': item['id'], 'first': item, 'latest': item}
            for item in items
        ],
    }


def test_tier_classification_hard_rules_and_real_contracts():
    # Direct unit assertions on classify_source_tier
    assert classify_source_tier(kind='channel', source_type='feed')[0] == 'T1'
    assert classify_source_tier(kind='channel', source_type='page', adapter='sitemap')[0] == 'T1'
    assert classify_source_tier(kind='blogger', platform='blog', method='official-feed', login=False)[0] == 'T1'
    assert classify_source_tier(kind='blogger', platform='youtube', method='public-channel-feed', login=False)[0] == 'T1'

    assert classify_source_tier(kind='blogger', platform='telegram', method='public-telegram-channel', login=False)[0] == 'T2'
    assert classify_source_tier(kind='blogger', platform='x', method='existing-public-reader', login=False)[0] == 'T2'
    assert classify_source_tier(kind='blogger', platform='jike', method='public-rsshub-no-login', login=False)[0] == 'T2'
    assert classify_source_tier(kind='blogger', platform='wechat', method='wechat2rss-public-feed', login=False)[0] == 'T2'

    assert classify_source_tier(
        kind='blogger', platform='weibo', method='weibo-ajax-secondary-account-cookie', login=True
    )[0] == 'T3'
    assert classify_source_tier(
        kind='blogger', platform='wechat', method='weread-secondary-account-qr', login=True
    )[0] == 'T3'

    # Verify against real tracked rebang/contract/channels.json & bloggers.json (read-only)
    report = audit_sources(
        month='2026-12',
        channels_path=DEFAULT_CHANNELS_PATH,
        bloggers_path=DEFAULT_BLOGGERS_PATH,
        health_path=None,
        archive_dir=None,
        events_shadow_dir=None,
        as_of='2026-12-22',
    )
    by_id = {row['source_id']: row for row in report['sources']}

    assert by_id['bbc-world']['tier'] == 'T1'
    assert by_id['anthropic-official']['tier'] == 'T1'
    assert by_id['blog-ruanyifeng']['tier'] == 'T1'
    assert by_id['youtube-UCbfYPyITQ-7l4upoX8nvctg']['tier'] == 'T1'

    assert by_id['tnews365']['tier'] == 'T2'
    assert by_id['x-karpathy']['tier'] == 'T2'
    assert by_id['jike-7B1385A9-FCC9-4446-B8CE-472EAF6817B2']['tier'] == 'T2'
    # PR-D migrated MacTalk to login=false public wechat2rss relay (must NOT be misclassified as T3)
    assert by_id['wechat-MacTalk']['tier'] == 'T2'

    assert by_id['weibo-linfcstmr']['tier'] == 'T3'
    assert by_id['wechat-独立开发变现周刊']['tier'] == 'T3'

    # Disabled channel sources keep enabled=False
    assert by_id['guardian-world']['enabled'] is False


def test_30_day_window_stale_over_7d_and_t3_zero_ref_recommendations(tmp_path: Path):
    channels_p, bloggers_p = _synthetic_configs(tmp_path)
    archive_dir = tmp_path / 'archive'
    shadow_dir = tmp_path / 'events-shadow'
    health_p = tmp_path / 'health.json'

    # Anchor end date = 2026-12-22 -> 30-day window is [2026-11-23, 2026-12-22]
    # Day outside 30-day window (2026-11-22) must be ignored!
    _write_json(
        archive_dir / '2026-11-22.json',
        _archive_day('2026-11-22', [
            {'id': 'bbc-world:too-old', 'source_id': 'bbc-world', 'published_at': '2026-11-22T12:00:00+08:00'},
        ]),
    )
    # Day 1 of 30-day window (2026-11-23) must be included!
    _write_json(
        archive_dir / '2026-11-23.json',
        _archive_day('2026-11-23', [
            {'id': 'bbc-world:day1', 'source_id': 'bbc-world', 'published_at': '2026-11-23T09:00:00+08:00'},
        ]),
    )
    # 8 days before 2026-12-22 (2026-12-14): strictly >7 days -> STALE!
    _write_json(
        archive_dir / '2026-12-14.json',
        _archive_day('2026-12-14', [
            {'id': 'blog-quietblog:1', 'source_id': 'blog-quietblog', 'published_at': '2026-12-14T18:00:00+08:00'},
        ]),
    )
    # Exactly 7 days before 2026-12-22 (2026-12-15): 7 is NOT >7 -> NOT stale!
    _write_json(
        archive_dir / '2026-12-15.json',
        _archive_day('2026-12-15', [
            {'id': 'blog-ruanyifeng:1', 'source_id': 'blog-ruanyifeng', 'published_at': '2026-12-15T10:00:00+08:00'},
        ]),
    )
    # Recent items across T1 / T2 / T3 on 2026-12-21
    _write_json(
        archive_dir / '2026-12-21.json',
        _archive_day('2026-12-21', [
            {'id': 'bbc-world:recent', 'source_id': 'bbc-world', 'published_at': '2026-12-21T10:00:00+08:00',
             'highlight': True},
            # Duplicate of day1 id must not double-count
            {'id': 'bbc-world:day1', 'source_id': 'bbc-world', 'published_at': '2026-11-23T09:00:00+08:00'},
            {'id': 'anthropic-official:1', 'source_id': 'anthropic-official',
             'published_at': '2026-12-21T11:00:00+08:00'},
            {'id': 'youtube-UC001:1', 'source_id': 'youtube-UC001', 'published_at': '2026-12-21T12:00:00+08:00'},
            {'id': 'tnews365:1', 'source_id': 'tnews365', 'published_at': '2026-12-21T13:00:00+08:00',
             'blogger': {'platform': 'telegram', 'handle': 'tnews365'}},
            {'id': 'x-karpathy:1', 'source_id': 'x-karpathy', 'published_at': '2026-12-21T14:00:00+08:00'},
            {'id': 'jike-jike-u1:1', 'source_id': 'jike-jike-u1', 'published_at': '2026-12-21T15:00:00+08:00'},
            {'id': 'wechat-mactalk-rss:1', 'source_id': 'wechat-mactalk-rss',
             'published_at': '2026-12-21T15:30:00+08:00'},
            # T3 weibo-wb-valued: 5 items + cited in shadow -> keep!
            *[
                {'id': f'weibo-wb-valued:{idx}', 'source_id': 'weibo-wb-valued',
                 'published_at': f'2026-12-21T0{idx}:00:00+08:00'}
                for idx in range(1, 6)
            ],
            # T3 weibo-wb-zeroref: 5 items, healthy, recent, but ZERO shadow refs -> T3 drop candidate!
            *[
                {'id': f'weibo-wb-zeroref:{idx}', 'source_id': 'weibo-wb-zeroref',
                 'published_at': f'2026-12-21T1{idx}:00:00+08:00'}
                for idx in range(1, 6)
            ],
        ]),
    )

    # Public health.json snapshot (real rebang.health/1 nested structure)
    _write_json(
        health_p,
        {
            'schema': 'rebang.health/1',
            'generated_at': '2026-12-22T16:00:00+08:00',
            'sources': [
                {'id': 'bbc-world', 'name': 'BBC World', 'group': '时事', 'status': 'ok',
                 'last_ok_at': '2026-12-22T15:50:00+08:00', 'count': 2, 'reason': None},
                {'id': 'guardian-world', 'name': '卫报 World', 'group': '时事', 'status': 'disabled',
                 'last_ok_at': None, 'count': 0, 'reason': None},
                {
                    'id': 'weibo',
                    'name': '微博',
                    'group': '博主',
                    'status': 'login_expired',
                    'accounts': [
                        {'id': 'weibo-wb-valued', 'name': '高价值微博', 'status': 'ok',
                         'last_ok_at': '2026-12-22T15:50:00+08:00', 'reason': None},
                        {'id': 'weibo-wb-zeroref', 'name': '零引用微博', 'status': 'ok',
                         'last_ok_at': '2026-12-22T15:50:00+08:00', 'reason': None},
                        {'id': 'weibo-wb-dead', 'name': '失效微博', 'status': 'login_expired',
                         'last_ok_at': '2026-12-01T08:00:00+08:00', 'reason': '微博需要重新登录'},
                    ],
                },
                {
                    'id': 'wechat',
                    'name': '公众号',
                    'group': '博主',
                    'status': 'login_expired',
                    'accounts': [
                        {'id': 'wechat-mactalk-rss', 'name': 'MacTalk', 'status': 'ok',
                         'last_ok_at': '2026-12-22T15:50:00+08:00', 'reason': None},
                        {'id': 'wechat-weread-only', 'name': '微信读书独享号', 'status': 'login_expired',
                         'last_ok_at': '2026-12-02T08:00:00+08:00', 'reason': '微信读书需要重新登录'},
                    ],
                },
            ],
        },
    )

    # Optional events-shadow dir: cites bbc-world and weibo-wb-valued (by both source_ids & item_id),
    # plus an out-of-window file that must be ignored
    _write_json(
        shadow_dir / 'events-2026-12-21.json',
        {
            'schema': 'rebang.events-shadow/1',
            'generated_at': '2026-12-21T20:45:00+08:00',
            'events': [
                {
                    'id': 'evt-1',
                    'published_at': '2026-12-21T16:00:00+08:00',
                    # Both source_ids and items mention bbc-world -> counted once for evt-1
                    'source_ids': ['bbc-world'],
                    'items': [{'id': 'bbc-world:recent', 'source_id': 'bbc-world'}, 'weibo-wb-valued:1'],
                },
                {
                    'id': 'evt-2',
                    'published_at': '2026-12-21T19:00:00+08:00',
                    'items': ['weibo-wb-valued:2', {'source_id': 'tnews365'}],
                },
            ],
        },
    )
    _write_json(
        shadow_dir / 'events-2026-10-01.json',
        {
            'events': [
                {'id': 'evt-old', 'source_ids': ['weibo-wb-zeroref']},
            ],
        },
    )

    report = audit_sources(
        month='2026-12',
        channels_path=channels_p,
        bloggers_path=bloggers_p,
        health_path=health_p,
        archive_dir=archive_dir,
        events_shadow_dir=shadow_dir,
    )

    assert report['schema'] == AUDIT_SCHEMA
    assert report['read_only'] is True
    assert report['config_modified'] is False
    # Window end derived deterministically from health.generated_at (2026-12-22)
    assert report['window']['start_date'] == '2026-11-23'
    assert report['window']['end_date'] == '2026-12-22'
    assert report['inputs']['archive_available'] is True
    assert report['inputs']['archive_days_scanned'] == 4
    assert report['inputs']['events_shadow_available'] is True
    assert report['inputs']['events_shadow_files_scanned'] == 1

    by_id = {row['source_id']: row for row in report['sources']}

    # 30-day counts & dedup check
    assert by_id['bbc-world']['items_30d'] == 2  # day1 + recent (too-old excluded, dup ignored)
    assert by_id['bbc-world']['active_days_30d'] == 2
    assert by_id['bbc-world']['highlights_30d'] == 1
    assert by_id['bbc-world']['shadow_refs'] == 1  # deduplicated within evt-1
    assert by_id['weibo-wb-valued']['shadow_refs'] == 2  # evt-1 + evt-2
    assert by_id['tnews365']['shadow_refs'] == 1
    assert by_id['weibo-wb-zeroref']['shadow_refs'] == 0  # old shadow file ignored

    # Stale >7 days boundary check
    assert by_id['blog-ruanyifeng']['days_since_last_item'] == 7
    assert by_id['blog-ruanyifeng']['stale_over_7d'] is False
    assert by_id['blog-quietblog']['days_since_last_item'] == 8
    assert by_id['blog-quietblog']['stale_over_7d'] is True
    assert by_id['weibo-wb-dead']['stale_over_7d'] is True
    assert by_id['wechat-weread-only']['stale_over_7d'] is True
    # Disabled sources are NOT reported as stale alerts
    assert by_id['guardian-world']['stale_over_7d'] is False

    stale_ids = {row['source_id'] for row in report['stale_over_7d']}
    assert stale_ids == {'blog-quietblog', 'weibo-wb-dead', 'wechat-weread-only'}

    # T3 zero-ref & low-output drop candidates
    drop_by_id = {row['source_id']: row for row in report['t3_drop_candidates']}
    assert set(drop_by_id) == {'weibo-wb-dead', 'wechat-weread-only', 'weibo-wb-zeroref'}
    assert 'weibo-wb-valued' not in drop_by_id
    assert 'blog-quietblog' not in drop_by_id  # T1 never appears in T3 drop list
    assert drop_by_id['weibo-wb-dead']['priority'] == 'high'
    assert drop_by_id['wechat-weread-only']['priority'] == 'high'
    assert drop_by_id['weibo-wb-zeroref']['priority'] == 'medium'
    assert 't3_zero_shadow_refs' in drop_by_id['weibo-wb-zeroref']['reason_codes']

    # Markdown decision card contains all 4 required sections and key rows
    md = render_markdown(report)
    assert '拾光资讯月度源价值审计决策卡（2026-12）' in md
    assert '## 一、摘要统计（T1 / T2 / T3 硬分级）' in md
    assert '## 二、T3 低产出 / 零引用下架建议（需阿欢拍板）' in md
    assert '## 三、断更 >7 天清单' in md
    assert '## 四、分级全表（T1 / T2 / T3）' in md
    assert 'weibo-wb-dead' in md
    assert 'weibo-wb-zeroref' in md
    assert 'blog-quietblog' in md


def test_missing_optional_directories_graceful_degradation(tmp_path: Path):
    channels_p, bloggers_p = _synthetic_configs(tmp_path)
    missing_health = tmp_path / 'does-not-exist-health.json'
    missing_archive = tmp_path / 'does-not-exist-archive'
    missing_shadow = tmp_path / 'does-not-exist-events-shadow'

    report = audit_sources(
        month='2026-11',
        channels_path=channels_p,
        bloggers_path=bloggers_p,
        health_path=missing_health,
        archive_dir=missing_archive,
        events_shadow_dir=missing_shadow,
    )

    assert report['window']['start_date'] == '2026-11-01'
    assert report['window']['end_date'] == '2026-11-30'
    assert report['inputs']['health_available'] is False
    assert report['inputs']['archive_available'] is False
    assert report['inputs']['events_shadow_available'] is False
    assert report['summary']['total_items_30d'] == 0
    assert report['summary']['total_shadow_refs'] == 0
    assert report['stale_over_7d'] == []
    assert report['t3_drop_candidates'] == []
    assert all(row['items_30d'] == 0 and row['shadow_refs'] == 0 for row in report['sources'])

    md = render_markdown(report)
    assert '优雅降级为 0' in md


def test_degraded_shadow_only_still_flags_dead_t3_without_false_positive_on_active_t3(tmp_path: Path):
    channels_p, bloggers_p = _synthetic_configs(tmp_path)
    archive_dir = tmp_path / 'archive'
    missing_shadow = tmp_path / 'missing-events-shadow'

    _write_json(
        archive_dir / '2026-12-20.json',
        _archive_day('2026-12-20', [
            *[
                {'id': f'weibo-wb-valued:{i}', 'source_id': 'weibo-wb-valued',
                 'published_at': f'2026-12-20T1{i}:00:00+08:00'}
                for i in range(1, 5)
            ],
            {'id': 'weibo-wb-zeroref:1', 'source_id': 'weibo-wb-zeroref',
             'published_at': '2026-12-20T18:00:00+08:00'},
        ]),
    )

    report = audit_sources(
        month='2026-12',
        channels_path=channels_p,
        bloggers_path=bloggers_p,
        health_path=None,
        archive_dir=archive_dir,
        events_shadow_dir=missing_shadow,
        as_of='2026-12-22',
    )

    assert report['inputs']['events_shadow_available'] is False
    assert report['summary']['total_shadow_refs'] == 0
    drop_ids = {row['source_id'] for row in report['t3_drop_candidates']}
    # wb-valued has 4 items (>3) and is recent -> NOT falsely dropped when shadow is disabled
    assert 'weibo-wb-valued' not in drop_ids
    # wb-zeroref has only 1 item (<=3), wb-dead & weread-only have 0 items -> flagged
    assert {'weibo-wb-zeroref', 'weibo-wb-dead', 'wechat-weread-only'} == drop_ids


def test_cli_atomic_outputs_and_original_configs_untouched(tmp_path: Path):
    out_dir = tmp_path / 'reports'
    channels_before = _sha256(DEFAULT_CHANNELS_PATH)
    bloggers_before = _sha256(DEFAULT_BLOGGERS_PATH)

    rc = audit_cli_main([
        '--out', str(out_dir),
        '--month', '2026-12',
        '--as-of', '2026-12-22',
        '--channels', str(DEFAULT_CHANNELS_PATH),
        '--bloggers', str(DEFAULT_BLOGGERS_PATH),
        '--health', str(tmp_path / 'no-health.json'),
        '--archive', str(tmp_path / 'no-archive'),
        '--events-shadow', str(tmp_path / 'no-shadow'),
    ])
    assert rc == 0

    md_path = out_dir / 'source-audit-2026-12.md'
    json_path = out_dir / 'source-audit-2026-12.json'
    assert md_path.is_file()
    assert json_path.is_file()
    # No leftover temporary files after atomic replace
    assert [p.name for p in sorted(out_dir.iterdir())] == [
        'source-audit-2026-12.json',
        'source-audit-2026-12.md',
    ]

    parsed = json.loads(json_path.read_text(encoding='utf-8'))
    assert parsed['schema'] == AUDIT_SCHEMA
    assert parsed['month'] == '2026-12'
    assert parsed['config_modified'] is False
    assert parsed['summary']['total_sources'] > 0

    # Original contract configs are byte-for-byte untouched
    assert _sha256(DEFAULT_CHANNELS_PATH) == channels_before
    assert _sha256(DEFAULT_BLOGGERS_PATH) == bloggers_before


def test_python_module_entrypoint_and_invalid_month_rejected(tmp_path: Path):
    out_dir = tmp_path / 'cli-out'
    proc = subprocess.run(
        [
            sys.executable, '-m', 'rebang.audit',
            '--out', str(out_dir),
            '--month', '2026-12',
            '--as-of', '2026-12-22',
            '--health', str(tmp_path / 'none.json'),
            '--archive', str(tmp_path / 'none-archive'),
            '--events-shadow', str(tmp_path / 'none-shadow'),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)
    assert summary['ok'] is True
    assert Path(summary['md_path']).is_file()
    assert Path(summary['json_path']).is_file()

    # Path-traversal / bad month must be rejected cleanly without creating files
    bad_dir = tmp_path / 'bad-out'
    rc_bad = audit_cli_main(['--out', str(bad_dir), '--month', '../2026-12'])
    assert rc_bad == 2
    assert not bad_dir.exists()

    with pytest.raises(ValueError):
        write_audit_reports({'month': '2026-13'}, bad_dir)


def test_audit_module_is_strictly_offline_and_credential_free():
    """静态红队核验：rebang/audit 不导入网络库、不碰凭据/sqlite/tg.db。"""
    forbidden_modules = {'urllib', 'http', 'socket', 'requests', 'httpx', 'sqlite3', 'ssl'}
    audit_dir = REPO_ROOT / 'rebang' / 'audit'
    for py_file in sorted(audit_dir.glob('*.py')):
        source = py_file.read_text(encoding='utf-8')
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split('.')[0]
                    assert top not in forbidden_modules, f'{py_file.name} imports forbidden {alias.name}'
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split('.')[0]
                assert top not in forbidden_modules, f'{py_file.name} imports forbidden {node.module}'
        assert 'private_file' not in source
        assert '.env' not in source
        assert 'weibo-cookie' not in source
        assert 'weread-session' not in source


def test_red_team_corrupt_inputs_jsonl_shadow_health_only_stale_and_md_escaping(tmp_path: Path):
    channels_p, bloggers_p = _synthetic_configs(tmp_path)
    # Inject a pipe & newline in a synthetic channel name to test Markdown table escaping
    ch_data = json.loads(channels_p.read_text(encoding='utf-8'))
    ch_data['channels'][0]['sources'][0]['name'] = 'BBC | World\nNews'
    _write_json(channels_p, ch_data)

    archive_dir = tmp_path / 'archive'
    archive_dir.mkdir()
    # Corrupt archive day file + non-date noise file
    (archive_dir / '2026-02-28.json').write_text('{not-valid-json', encoding='utf-8')
    (archive_dir / 'index.json').write_text('{"ids": {}}', encoding='utf-8')

    shadow_dir = tmp_path / 'events-shadow'
    shadow_dir.mkdir()
    (shadow_dir / 'shadow-2026-02-20.jsonl').write_text(
        '\n'.join([
            '{corrupt-line',
            json.dumps({'id': 'jl-1', 'source_ids': ['bbc-world', 'weibo-wb-valued']}),
            json.dumps({'source_counts': {'tnews365': 3, 'bbc-world': 2}}),
        ]) + '\n',
        encoding='utf-8',
    )

    health_p = _write_json(
        tmp_path / 'health.json',
        {
            'schema': 'rebang.health/1',
            'generated_at': '2026-02-28T10:00:00+08:00',
            'sources': [
                {'id': 'bbc-world', 'name': 'BBC', 'status': 'ok', 'last_ok_at': '2026-02-28T09:50:00+08:00'},
                {
                    'id': 'weibo',
                    'name': '微博',
                    'status': 'login_expired',
                    'accounts': [
                        {'id': 'weibo-wb-dead', 'name': '失效微博', 'status': 'login_expired',
                         'last_ok_at': '2026-02-10T08:00:00+08:00', 'reason': '微博需要重新登录'},
                    ],
                },
            ],
        },
    )

    report = audit_sources(
        month='2026-02',
        channels_path=channels_p,
        bloggers_path=bloggers_p,
        health_path=health_p,
        archive_dir=archive_dir,
        events_shadow_dir=shadow_dir,
    )

    # Non-leap Feb 2026 window: 2026-01-30 ~ 2026-02-28 (30 days)
    assert report['window']['start_date'] == '2026-01-30'
    assert report['window']['end_date'] == '2026-02-28'
    assert report['inputs']['archive_available'] is False
    assert report['inputs']['events_shadow_available'] is True
    assert len(report['warnings']) == 2  # corrupt archive + corrupt jsonl line

    by_id = {row['source_id']: row for row in report['sources']}
    assert by_id['bbc-world']['shadow_refs'] == 3  # 1 from jl-1 + 2 from source_counts
    assert by_id['tnews365']['shadow_refs'] == 3
    assert by_id['weibo-wb-valued']['shadow_refs'] == 1
    # Health-only stale detection catches login_expired >7d even when archive failed to parse
    assert by_id['weibo-wb-dead']['stale_over_7d'] is True
    assert by_id['bbc-world']['stale_over_7d'] is False

    md = render_markdown(report)
    assert 'BBC \\| World News' in md

