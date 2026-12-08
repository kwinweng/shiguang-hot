"""Offline coverage of the public source-health snapshot."""
import json
import sqlite3
from datetime import timedelta

import pytest

from rebang.contract import load_bloggers, load_channels
from rebang.ingest.core import collect
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news as news_item


@pytest.fixture
def health_files(tmp_path):
    root = tmp_path / 'in'
    root.mkdir()
    old = (NOW - timedelta(days=3)).isoformat()
    current = NOW.isoformat()
    raw = 'https://private.invalid/api?token=SEKRIT /Users/private/.config/session'
    cutoff = NOW - timedelta(days=14)
    items = [news_item('HuaErJie1', 'finance', 1, published_at=cutoff.isoformat()),
             news_item('scitech_fans', 'tech-ai', 1, published_at=(cutoff - timedelta(seconds=1)).isoformat())]
    news = dict(envelope(items, 'ingest'), sources=[
        {'id': 'tnews365', 'status': 'ok', 'count': 24, 'collection_ok': False,
         'fetched_at': current, 'last_ok_at': old, 'error': raw},
        {'id': 'bbc-world', 'status': 'error', 'count': 15, 'fetched_at': old, 'error': 'network'},
        {'id': 'guardian-world', 'channel': 'current', 'status': 'error', 'error': 'blocked', 'count': 22, 'fetched_at': old},
        {'id': 'cna-world', 'status': 'error', 'error': 'blocked', 'count': 0},
        {'id': 'HuaErJie1', 'status': 'ok', 'count': 1, 'fetched_at': current},
        {'id': 'scitech_fans', 'status': 'ok', 'count': 1, 'fetched_at': current},
        {'id': 'se7enw', 'status': 'ok', 'count': 0, 'fetched_at': current},
        {'id': 'apple-newsroom', 'status': 'empty', 'count': 0, 'fetched_at': current},
        {'id': 'google-blog', 'status': 'not_fetched', 'count': 0},
        {'id': 'hot-daily', 'status': 'ok', 'count': 0, 'fetched_at': current},
    ])
    names = {p['id']: [a['handle'] for a in p['accounts']] for p in load_bloggers()['platforms']}
    blogs = dict(envelope([], 'bloggers'), platforms=[
        {'id': 'weibo', 'status': 'ok', 'accounts': [
            {'handle': names['weibo'][0], 'status': 'ok', 'last_ok_at': current, 'count': 10, 'new': 4},
            {'handle': names['weibo'][1], 'status': 'login_expired', 'last_ok_at': old, 'count': 8,
             'error': 'weibo_cookie_expired', 'reason': raw, 'detail': raw, 'via': raw},
        ]},
        {'id': 'x', 'status': 'ok', 'accounts': [
            {'handle': names['x'][0], 'status': 'ok', 'last_ok_at': current, 'dump_at': old, 'count': 10, 'new': 2},
            {'handle': names['x'][1], 'status': 'error', 'error': 'x_dump_stale', 'dump_at': old, 'count': 0},
        ]},
        {'id': 'youtube', 'status': 'empty', 'accounts': [
            {'handle': handle, 'status': 'empty', 'last_ok_at': current, 'count': 0} for handle in names['youtube']
        ]},
    ])
    for entry in (news, blogs):
        (root / f'{entry["producer"]}.json').write_text(json.dumps(entry), encoding='utf-8')
    output = tmp_path / 'site'
    builder.build(output, root, now=NOW, hot_archive_dir=tmp_path / 'hot')
    return output / 'data'


@pytest.fixture
def health(health_files):
    return json.loads((health_files / 'health.json').read_text())


def test_health_contract_covers_news_channels_and_blogger_platforms(health):
    from rebang.contract import HEALTH_SCHEMA

    assert health['schema'] == HEALTH_SCHEMA
    assert health['generated_at'] == NOW.isoformat()
    assert {r['id']: r['group'] for r in health['sources'] if 'accounts' not in r} == {
        s['id']: c['name'] for c in load_channels()['channels'] for s in c['sources']
    }
    assert {r['id']: len(r['accounts']) for r in health['sources'] if 'accounts' in r} == {
        p['id']: len(p['accounts']) for p in load_bloggers()['platforms']
    }
    assert 'zhihu' not in {r['id'] for r in health['sources']}


def test_news_health_reuses_latest_run_and_retained_count(health):
    news = {r['id']: r for r in health['sources'] if 'accounts' not in r}
    tg_plat = next(r for r in health['sources'] if r['id'] == 'telegram')
    tg = {a['id']: a for a in tg_plat['accounts']}
    old = (NOW - timedelta(days=3)).isoformat()
    assert (tg['tnews365']['status'], tg['tnews365']['last_ok_at'], tg['tnews365']['count']) == ('failed', old, 24)
    assert (news['bbc-world']['status'], news['bbc-world']['last_ok_at'], news['bbc-world']['run_count']) == ('failed', old, 0)
    assert (news['guardian-world']['status'], news['guardian-world']['last_ok_at']) == ('disabled', None)
    assert news['guardian-world']['run_count'] is None
    assert (news['cna-world']['status'], news['cna-world']['reason'], news['cna-world']['last_ok_at']) == (
        'failed', '来源拒绝访问', None)
    assert tg['HuaErJie1']['status'] == 'ok'
    assert (news['apple-newsroom']['status'], news['apple-newsroom']['count'], news['apple-newsroom']['last_ok_at']) == (
        'empty', 0, NOW.isoformat())
    for sid in ('scitech_fans', 'se7enw'):
        assert (tg[sid]['status'], tg[sid]['count'], tg[sid]['last_ok_at']) == ('empty', 0, NOW.isoformat())
    assert news['google-blog']['status'] == 'not_configured'


def test_platform_rollup_exposes_partial_failure_and_x_dump_age(health):
    platforms = {r['id']: r for r in health['sources'] if 'accounts' in r}
    assert (platforms['weibo']['status'], platforms['weibo']['last_ok_at'], platforms['weibo']['count']) == (
        'login_expired', NOW.isoformat(), 18)
    assert platforms['weibo']['run_count'] == 4
    assert platforms['weibo']['issue_since'] == (NOW - timedelta(days=3)).isoformat()
    assert platforms['x']['status'] == 'stale'
    assert platforms['x']['issue_since'] == (NOW - timedelta(days=3)).isoformat()
    assert platforms['youtube']['status'] == 'ok'


def test_health_omits_raw_errors_configuration_and_input_metadata(health):
    text = json.dumps(health, ensure_ascii=False)
    for value in ('SEKRIT', 'private.invalid', '/Users/', 'http', 'Cookie', 'detail', 'via'):
        assert value not in text
    rows = {r['id']: r for r in health['sources']}
    tg_accounts = {a['id']: a for a in rows['telegram']['accounts']}
    assert tg_accounts['tnews365']['reason'] == '电报本轮采集失败'
    assert rows['bbc-world']['reason'] == '网络连接失败'


def test_tg_success_survives_an_overwritten_failed_status(tmp_path):
    database = tmp_path / 'fixture.sqlite'
    cache = tmp_path / 'cache'
    with sqlite3.connect(database) as con:
        con.execute('create table msg(ch text, id int, ts text, text text)')
        con.execute('create table status(ch text primary key, ok int, err text, at text)')
        con.execute('insert into status values (?, ?, ?, ?)', ('tnews365', 1, None, NOW.isoformat()))
        con.commit()
        first = collect(NOW, db=database, cache=cache, inbox_loader=lambda _: [], translator=None)
        later = NOW + timedelta(hours=1)
        con.execute('update status set ok=0, err=?, at=?', ('private error', later.isoformat()))
    second = collect(later, db=database, cache=cache, inbox_loader=lambda _: [], translator=None)
    row = lambda result: next(r for r in result['sources'] if r['id'] == 'tnews365')
    assert row(first)['last_ok_at'] == NOW.isoformat()
    assert row(second)['last_ok_at'] == NOW.isoformat()
    assert row(second)['collection_ok'] is False


def test_home_metadata_summarizes_the_same_top_level_sources(health_files, health):
    meta = json.loads((health_files / 'meta.json').read_text())
    rows = health['sources']
    assert meta['health_summary'] == {'total': len(rows), 'issues': sum(row['status'] not in ('ok', 'disabled') for row in rows)}
    current = next(channel for channel in meta['channels'] if channel['slug'] == 'current')
    assert all(row['id'] != 'guardian-world' for row in current['unavailable'])
    assert set(meta['health_summary']) == {'total', 'issues'}


def test_health_rejects_bad_times_and_distinguishes_unknown_status():
    from rebang.site.health import build_health

    future = (NOW + timedelta(hours=1)).isoformat()
    old = (NOW - timedelta(hours=40)).isoformat()
    handle = next(p for p in load_bloggers()['platforms'] if p['id'] == 'x')['accounts'][0]['handle']
    for dump_at in (None, 'broken', future, old):
        result = build_health([('test.json', {
            'sources': [
                {'id': 'bbc-world', 'status': 'ok', 'fetched_at': future},
                {'id': 'cna-world', 'status': 'ok', 'fetched_at': '9999-12-31T23:00:00+00:00'},
                {'id': 'apple-newsroom', 'status': 'new-state', 'fetched_at': NOW.isoformat()},
                {'id': 'google-blog', 'status': 'not_fetched'},
            ],
            'platforms': [{'id': 'x', 'accounts': [
                {'handle': handle, 'status': 'error', 'error': 'x_dump_stale', 'last_ok_at': old, 'dump_at': dump_at},
            ]}],
        })], [], NOW)
        rows = {r['id']: r for r in result['sources']}
        for sid in ('bbc-world', 'cna-world'):
            assert (rows[sid]['status'], rows[sid]['last_ok_at']) == ('failed', None)
        assert rows['apple-newsroom']['status'] == 'unknown'
        assert rows['google-blog']['status'] == 'not_configured'
        x = next(r for r in rows['x']['accounts'] if r['id'] == f'x-{handle}')
        assert x['status'] == ('stale' if dump_at == old else 'failed')
        assert ('超过 36 小时' in x['reason']) == (dump_at == old)


def test_ingest_ignores_extreme_and_future_telegram_success_times(tmp_path):
    db = tmp_path / 'fixture.sqlite'
    cache = tmp_path / 'cache'
    cache.mkdir()
    future = (NOW + timedelta(days=2)).isoformat()
    (cache / 'telegram-health.json').write_text(json.dumps({'tnews365': future}))
    with sqlite3.connect(db) as con:
        con.execute('create table msg(ch text, id int, ts text, text text)')
        con.execute('create table status(ch text primary key, ok int, err text, at text)')
        con.execute('insert into status values (?, ?, ?, ?)', ('tnews365', 1, None, '9999-12-31T23:00:00+00:00'))
    options = dict(db=db, cache=cache, inbox_loader=lambda _: [], translator=None)
    result = collect(NOW, **options)
    row = next(r for r in result['sources'] if r['id'] == 'tnews365')
    assert row['last_ok_at'] is None
    assert json.loads((cache / 'telegram-health.json').read_text()) == {}
    with sqlite3.connect(db) as con:
        con.execute('update status set at=?', (NOW.isoformat(),))
    result = collect(NOW, **options)
    assert next(r for r in result['sources'] if r['id'] == 'tnews365')['last_ok_at'] == NOW.isoformat()


def test_translation_health_normal_consecutive_failures_and_missing_store(tmp_path):
    from rebang.site.health import build_health, check_translation_health

    store = tmp_path / 'translate-private' / 'requests.sqlite3'
    log = tmp_path / 'logs' / 'translate.log'

    # 1) Missing store (read-only check must NOT create store or directory).
    missing = check_translation_health(store_path=store, log_path=log)
    assert missing['status'] == 'alert'
    assert missing['alert'] is True
    assert missing['request_store_present'] is False
    assert missing['log_present'] is False
    assert missing['alerts'] == ['request_store_missing']
    assert '缺失' in missing['reason']
    assert not store.exists()
    assert not store.parent.exists()

    # Symlink to a file is rejected by RequestStore fail-closed lstat, so it also alerts missing.
    target = tmp_path / 'real.sqlite3'
    target.write_bytes(b'placeholder')
    store.parent.mkdir(parents=True)
    store.symlink_to(target)
    sym_res = check_translation_health(store_path=store, log_path=log)
    assert sym_res['status'] == 'alert'
    assert sym_res['request_store_present'] is False
    assert 'request_store_missing' in sym_res['alerts']
    store.unlink()

    # 2) Normal state: regular store file + recovered translate.log (historical failures followed by ok run).
    store.write_bytes(b'placeholder')
    log.parent.mkdir(parents=True)
    log.write_text(
        '{"error": "private request store unavailable"}\n'
        '{"error": "private request store unavailable"}\n'
        '{"model": "deepseek-flash", "selected": 4, "done": 4, "stopped": null, "errors": {}}\n'
        '[2026-12-08 03:20:00] exit=0\n',
        encoding='utf-8',
    )
    ok_res = check_translation_health(store_path=store, log_path=log)
    assert ok_res == {
        'status': 'ok',
        'alert': False,
        'alerts': [],
        'reason': None,
        'request_store_present': True,
        'log_present': True,
        'consecutive_exit_2': 0,
        'store_unavailable_count': 0,
    }

    # Single non-store transient exit 2 stays ok (< threshold=2).
    log.write_text(
        '{"model": "deepseek-flash", "selected": 2, "done": 2, "stopped": null, "errors": {}}\n'
        '{"model": "deepseek-flash", "selected": 2, "done": 0, "stopped": null, "errors": {"http 503": 1}}\n'
        '[2026-12-08 04:00:00] exit=2\n',
        encoding='utf-8',
    )
    single_blip = check_translation_health(store_path=store, log_path=log)
    assert single_blip['status'] == 'ok'
    assert single_blip['alert'] is False
    assert single_blip['consecutive_exit_2'] == 1
    assert single_blip['store_unavailable_count'] == 0

    # 3) Consecutive exit-2 + private request store unavailable (interleaved exit-3 lock must not reset streak).
    log.write_text(
        '{"model": "deepseek-flash", "selected": 1, "done": 1, "stopped": null, "errors": {}}\n'
        '{"error": "private request store unavailable"}\n'
        '[2026-12-08 04:20:00] exit=2\n'
        '{"error": "another translate run holds /Users/private/.translate.lock"}\n'
        '{"error": "private request store unavailable"}\n'
        '[2026-12-08 04:40:00] exit=2\n'
        '{"error": "private request store unavailable"}\n',
        encoding='utf-8',
    )
    alert_res = check_translation_health(store_path=store, log_path=log)
    assert alert_res['status'] == 'alert'
    assert alert_res['alert'] is True
    assert alert_res['request_store_present'] is True
    assert alert_res['consecutive_exit_2'] == 3
    assert alert_res['store_unavailable_count'] == 3
    assert alert_res['alerts'] == ['private_request_store_unavailable', 'consecutive_exit_2']
    assert '不可用' in alert_res['reason'] and '退出码 2' in alert_res['reason']
    # No path or raw log line leakage into public health output.
    serialized = json.dumps(alert_res, ensure_ascii=False)
    for forbidden in ('/Users/', str(tmp_path), 'requests.sqlite3', '.translate.lock', 'http'):
        assert forbidden not in serialized

    # Consecutive non-store exit 2 (shell + JSON summary) also triggers alert.
    log.write_text(
        '{"model": "deepseek-flash", "selected": 5, "done": 0, "stopped": "consecutive failures", "errors": {"http 502": 6}}\n'
        '2026-12-08 05:00:00 translate failed rc=2\n'
        '2026-12-08 05:20:00 translate failed exit code 2\n',
        encoding='utf-8',
    )
    exit2_only = check_translation_health(store_path=store, log_path=log)
    assert exit2_only['status'] == 'alert'
    assert exit2_only['alerts'] == ['consecutive_exit_2']
    assert exit2_only['consecutive_exit_2'] == 2
    assert exit2_only['store_unavailable_count'] == 0

    # End-to-end builder.build() surfaces health['translation'] from in_dir's sibling var dir.
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(envelope([], 'ingest')), encoding='utf-8')
    out_dir = tmp_path / 'site-out'
    builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=None)
    built_health = json.loads((out_dir / 'data/health.json').read_text(encoding='utf-8'))
    assert built_health['translation']['status'] == 'alert'
    assert built_health['translation']['alerts'] == ['consecutive_exit_2']
    assert str(tmp_path) not in json.dumps(built_health, ensure_ascii=False)
    # Direct build_health() with no translate paths keeps backward-compatible shape.
    direct = build_health([], [], NOW)
    assert 'translation' not in direct
