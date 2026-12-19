"""PR-B 红队边界回归测试（item:692 波次 1，100% 合成数据，0 真实联网，0 真实 sleep）。

覆盖 8 组核心边界：
1. builder 产物瘦身：精确排除顶层 brand/ 与 icons/src/，不误伤同名嵌套合法路径，保留全部运行时静态资产；
2. rebang/push 清理后全仓 import / lint / 建站 / 存档 / 校验零断链；
3. brief/generate.py cand_stats 含/不含 reason 双分支正常返回 skipped 并写 brief.jsonl、零 TypeError；
4. WereadError 多子错误码矩阵精确分类不吞并，下游 health.py 产出合法中文 reason 且零泄密；
5. 博客与 RSS 瞬时 network/timeout 错误精确重试 1 次（首次失败次次成功→ok；连续 2 次失败→报错且总调用===2）；
6. HTTP 403/404、login_expired、parse 错误严格 0 次重试（总调用===1）；
7. 电报平台混合状态聚合：17 ok + 2 empty → 顶层 ok（不误报平台 issues）；全 empty → empty；混入 failed/stale/login_expired/not_configured/unknown 准确告警；
8. 保持原有 toodaylab（retry_feed + http_5xx）与健康 schema 契约零回归。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rebang.archive import build as build_archive
from rebang.bloggers import run as blogger_run
from rebang.bloggers import weread
from rebang.bloggers.feed import FeedError
from rebang.brief import generate as brief_gen
from rebang.contract import HEALTH_SCHEMA, load_bloggers, load_channels, validate_items_envelope
from rebang.ingest import core as ingest_core
from rebang.site import builder
from rebang.site.health import build_health
from shiguang.ingest.http import FetchFailure
from tests.rebang_site_testdata import NOW, envelope, news as news_item
from tools import lint_repo_rules

ROOT = Path(__file__).resolve().parents[1]
BEIJING = timezone(timedelta(hours=8))
BRIEF_NOW = datetime(2026, 12, 17, 6, 30, tzinfo=BEIJING)

SAMPLE_RSS = (
    b'<rss version="2.0"><channel><title>Synthetic Feed</title>'
    b'<item><guid>synth-1</guid><title>Synthetic Headline</title>'
    b'<link>https://example.test/post-1</link>'
    b'<description>Synthetic summary for retry test.</description>'
    b'<pubDate>Sun, 15 Nov 2026 08:00:00 GMT</pubDate></item>'
    b'</channel></rss>'
)


# ---------- 1. builder 输出目录精确校验 ----------

def test_builder_excludes_top_level_brand_and_icons_src_but_keeps_runtime_assets(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: report.update(archive='test-skip'))
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(envelope([news_item('cna-world', 'current', 1)])), encoding='utf-8')
    out = tmp_path / 'site'
    builder.build(out, in_dir, now=NOW, hot_archive_dir=tmp_path / 'hot')

    # 排除的源图目录不存在于构建产物，但仓库原文件完整保留
    assert not (out / 'brand').exists()
    assert not (out / 'icons' / 'src').exists()
    assert (ROOT / 'web-v11' / 'brand' / 'shiguang-logo-light-1024.png').is_file()
    assert (ROOT / 'web-v11' / 'icons' / 'src' / 'blog.svg').is_file()

    # 运行时静态资源全部完整存在
    for rel in (
        'index.html', 'app.js', 'app.css', 'lib.js', 'health.js', 'manifest.webmanifest',
        'favicon.ico', 'apple-touch-icon.png', 'icon-192.png', 'icon-512.png', 'og-image.png',
        'features/brief.js', 'icons/blog.svg', 'icons/telegram.svg', 'icons/x.svg',
    ):
        assert (out / rel).is_file(), f'missing runtime asset: {rel}'
    assert any((out / 'fonts').iterdir())


def test_builder_ignore_callback_does_not_drop_nested_same_name_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: report.update(archive='test-skip'))
    web = tmp_path / 'web'
    (web / 'brand').mkdir(parents=True)
    (web / 'brand' / 'huge-raw.png').write_bytes(b'raw-brand')
    (web / 'icons' / 'src').mkdir(parents=True)
    (web / 'icons' / 'src' / 'raw.svg').write_text('<svg/>', encoding='utf-8')
    (web / 'icons' / 'blog.svg').write_text('<svg id="blog"/>', encoding='utf-8')
    # 同名嵌套合法目录不应被误伤
    (web / 'features' / 'brand').mkdir(parents=True)
    (web / 'features' / 'brand' / 'widget.js').write_text('console.log(1);\n', encoding='utf-8')
    (web / 'src').mkdir(parents=True)
    (web / 'src' / 'runtime.js').write_text('console.log(2);\n', encoding='utf-8')
    (web / 'icons' / 'nested' / 'src').mkdir(parents=True)
    (web / 'icons' / 'nested' / 'src' / 'keep.svg').write_text('<svg id="keep"/>', encoding='utf-8')
    # 原有排除规则（*.test.js、__pycache__）继续生效
    (web / 'sample.test.js').write_text('test();\n', encoding='utf-8')
    (web / '__pycache__').mkdir()
    (web / '__pycache__' / 'junk.pyc').write_bytes(b'pyc')
    (web / 'index.html').write_text('<!doctype html><html><head></head><body>ok</body></html>', encoding='utf-8')

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(envelope([news_item('cna-world', 'current', 1)])), encoding='utf-8')
    out = tmp_path / 'site'
    builder.build(out, in_dir, now=NOW, web_dir=web, hot_archive_dir=tmp_path / 'hot')

    assert not (out / 'brand').exists()
    assert not (out / 'icons' / 'src').exists()
    assert not (out / 'sample.test.js').exists()
    assert not (out / '__pycache__').exists()
    assert (out / 'icons' / 'blog.svg').is_file()
    assert (out / 'features' / 'brand' / 'widget.js').is_file()
    assert (out / 'src' / 'runtime.js').is_file()
    assert (out / 'icons' / 'nested' / 'src' / 'keep.svg').is_file()


# ---------- 2. rebang/push 清理后零断链 ----------

def test_rebang_push_removed_and_pipeline_lint_archive_clean(tmp_path, monkeypatch):
    assert not (ROOT / 'rebang' / 'push').exists()
    assert importlib.util.find_spec('rebang.push') is None
    assert lint_repo_rules.check_contract_and_types_sync(ROOT) == []

    archive_dir = tmp_path / 'archive'
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, archive_dir))
    in_dir, out = tmp_path / 'in', tmp_path / 'site'
    in_dir.mkdir()
    env = envelope([news_item('cna-world', 'current', 1)])
    assert validate_items_envelope(env) == []
    (in_dir / 'ingest.json').write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')
    report = builder.build(out, in_dir, now=NOW, web_dir=None, hot_archive_dir=tmp_path / 'hot')
    assert report['news'] == 1
    assert (out / 'data' / 'health.json').is_file()
    assert (out / 'data' / 'id-index.json').is_file()


# ---------- 3. brief/generate.py cand_stats 含/不含 reason 双分支 ----------

def test_brief_generate_skipped_handles_cand_stats_with_and_without_reason(tmp_path):
    called = []

    def fake_caller(payload, timeout):
        called.append(payload)
        return '{}', {}

    # 分支 1：空输入目录 -> select_candidates 返回含 'reason': 'no_inputs' 的 cand_stats
    empty_in = tmp_path / 'empty-in'
    empty_in.mkdir()
    archive1, state1, log1 = tmp_path / 'arch1', tmp_path / 'state1', tmp_path / 'brief1.jsonl'
    res1 = brief_gen.generate_brief(
        in_dir=empty_in,
        archive_dir=archive1,
        state_dir=state1,
        log_path=log1,
        now=BRIEF_NOW,
        caller=fake_caller,
    )
    assert res1['status'] == 'skipped'
    assert res1['reason'] == 'no_inputs'
    assert res1['raw_items'] == 0 and res1['public_items'] == 0
    lines1 = [json.loads(line) for line in log1.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(lines1) == 1 and lines1[0]['status'] == 'skipped' and lines1[0]['reason'] == 'no_inputs'
    assert not (state1 / f'{BRIEF_NOW.date().isoformat()}.state.json').exists()

    # 分支 2：存在有效信封但 24h 内无合格候选 -> cand_stats 不含 'reason' 键 -> 兜底 'no_candidates'
    stale_in = tmp_path / 'stale-in'
    stale_in.mkdir()
    old_item = news_item('cna-world', 'current', 1, published_at=(BRIEF_NOW - timedelta(days=5)).isoformat())
    (stale_in / 'ingest.json').write_text(json.dumps(envelope([old_item]), ensure_ascii=False), encoding='utf-8')
    archive2, state2, log2 = tmp_path / 'arch2', tmp_path / 'state2', tmp_path / 'brief2.jsonl'
    res2 = brief_gen.generate_brief(
        in_dir=stale_in,
        archive_dir=archive2,
        state_dir=state2,
        log_path=log2,
        now=BRIEF_NOW,
        caller=fake_caller,
    )
    assert res2['status'] == 'skipped'
    assert res2['reason'] == 'no_candidates'
    lines2 = [json.loads(line) for line in log2.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(lines2) == 1 and lines2[0]['status'] == 'skipped' and lines2[0]['reason'] == 'no_candidates'
    assert called == []


# ---------- 4. WereadError 多子错误码矩阵 + health.py 中文 reason ----------

@pytest.mark.parametrize(
    'weread_code, expected_status, expected_error, expected_health_status, expected_reason_sub',
    [
        ('login_expired', 'login_expired', 'wechat_weread_expired', 'login_expired', '微信读书需要重新登录'),
        ('book_not_found', 'error', 'wechat_book_not_found', 'failed', '微信读书未找到此公众号'),
        ('network', 'error', 'network', 'failed', '网络连接失败'),
        ('timeout', 'error', 'timeout', 'failed', '网络请求超时'),
        ('network_timeout', 'error', 'timeout', 'failed', '网络请求超时'),
        ('http_401', 'error', 'blocked', 'failed', '来源拒绝访问'),
        ('http_403', 'error', 'blocked', 'failed', '来源拒绝访问'),
        ('redirect_blocked', 'error', 'blocked', 'failed', '来源拒绝访问'),
        ('http_429', 'error', 'rate_limited', 'failed', '来源限制了请求频率'),
        ('http_502', 'error', 'http_5xx', 'failed', '来源服务暂时不可用'),
        ('http_404', 'error', 'http_status', 'failed', '来源返回异常状态'),
        ('cover_missing', 'error', 'parse', 'failed', '来源内容无法解析'),
        ('content_time_missing', 'error', 'parse', 'failed', '来源内容无法解析'),
        ('http_200_not_json', 'error', 'parse', 'failed', '来源内容无法解析'),
        ('api_-2041', 'error', 'wechat_api_error', 'failed', '微信读书接口返回异常'),
    ],
)
def test_weread_error_classification_matrix_and_health_reasons(
    tmp_path, weread_code, expected_status, expected_error, expected_health_status, expected_reason_sub
):
    sess_dir = tmp_path / 'priv'
    sess_dir.mkdir(mode=0o700)
    sess_path = sess_dir / 'weread-session.json'
    weread.save_session('12345', 'SKEY-synthetic-1', sess_path)

    def fail_get(url, session=None, timeout=25):
        if '/web/mp/articles?' in url:
            if weread_code == 'login_expired':
                raise weread.WereadError('login_expired')
            return {'errCode': -2041}
        if '/api/mp/cover?' in url:
            if weread_code == 'cover_missing':
                return {}
            if weread_code == 'content_time_missing':
                return {'reviewId': 'MP_WXS_1_tok', 'title': '合成文章'}
            raise weread.WereadError(weread_code)
        return {}

    def fail_text(url, session=None, timeout=40):
        return '<html>没有发布时间</html>'

    opts = blogger_run.Options(pause=0)
    opts.weread_session = sess_path
    opts.weread_books = tmp_path / 'books.json'
    opts.weread_get = fail_get
    opts.weread_get_text = fail_text

    def dummy_http(url):
        return SAMPLE_RSS

    env = blogger_run.run(('wechat',), http=dummy_http, now=NOW, opts=opts, sleep=lambda _: None)
    assert validate_items_envelope(env) == []
    wechat_plat = next(p for p in env['platforms'] if p['id'] == 'wechat')
    row = next(a for a in wechat_plat['accounts'] if a['handle'] == '独立开发变现周刊')
    assert row['status'] == expected_status
    assert row['error'] == expected_error
    if weread_code not in ('login_expired', 'book_not_found'):
        assert row['detail'] == weread_code

    snapshot = build_health([('bloggers.json', env)], env['items'], NOW)
    assert snapshot['schema'] == HEALTH_SCHEMA
    h_wechat = next(r for r in snapshot['sources'] if r['id'] == 'wechat')
    h_row = next(a for a in h_wechat['accounts'] if a['id'] == 'wechat-独立开发变现周刊')
    assert h_row['status'] == expected_health_status
    assert h_row['reason'] == expected_reason_sub
    # 不向公开 health.json 泄漏 detail 或原始 http 码
    serialized = json.dumps(snapshot, ensure_ascii=False)
    assert 'detail' not in serialized
    assert 'http_403' not in serialized


def test_weread_curl_distinguishes_timeout_from_generic_network():
    def timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired('curl', 25)

    with pytest.raises(weread.WereadError) as exc1:
        weread._curl('https://weread.qq.com/api/mp/cover', None, 25, '*/*', run=timeout_run)
    assert exc1.value.code == 'timeout'

    class FakeProc:
        def __init__(self, rc):
            self.returncode = rc
            self.stdout = ''

    with pytest.raises(weread.WereadError) as exc2:
        weread._curl('https://weread.qq.com/api/mp/cover', None, 25, '*/*', run=lambda *a, **k: FakeProc(28))
    assert exc2.value.code == 'timeout'

    with pytest.raises(weread.WereadError) as exc3:
        weread._curl('https://weread.qq.com/api/mp/cover', None, 25, '*/*', run=lambda *a, **k: FakeProc(7))
    assert exc3.value.code == 'network'


# ---------- 5 & 6. 博客与 RSS 瞬时错误 1 次重试 vs 非瞬时错误 0 次重试 ----------

@pytest.mark.parametrize('transient_exc', [
    FeedError('network'),
    FeedError('timeout'),
    TimeoutError('read timed out'),
    ConnectionResetError('reset by peer'),
])
def test_blog_feed_retries_once_on_transient_network_errors(transient_exc):
    platform = {'id': 'blog', 'name': '博客', 'accounts': [
        {'handle': 'synth-blog', 'name': '合成博客', 'feed': 'https://example.test/rss.xml'},
    ]}
    opts = blogger_run.Options(pause=0)

    # 首次失败，第二次成功 -> 最终 ok，总调用 === 2，sleep 1 次
    calls, sleeps = [], []

    def flaky_http(url):
        calls.append(url)
        if len(calls) == 1:
            raise transient_exc
        return SAMPLE_RSS

    rows, items = blogger_run._fetch_feeds(platform, platform['accounts'], flaky_http, NOW.isoformat(), opts,
                                           lambda a: a['feed'], sleeps.append)
    assert len(calls) == 2
    assert sleeps == [blogger_run.RETRY_FEED_BACKOFF_SECONDS]
    assert rows[0]['status'] == 'ok' and len(items) == 1

    # 连续两次失败 -> 报错，总调用 === 2，不再重试
    calls2, sleeps2 = [], []

    def always_fail(url):
        calls2.append(url)
        raise transient_exc

    rows2, items2 = blogger_run._fetch_feeds(platform, platform['accounts'], always_fail, NOW.isoformat(), opts,
                                             lambda a: a['feed'], sleeps2.append)
    assert len(calls2) == 2
    assert len(sleeps2) == 1
    assert rows2[0]['status'] == 'error'
    assert rows2[0]['error'] in ('network', 'timeout')
    assert items2 == []


@pytest.mark.parametrize('non_transient', [
    FeedError('blocked'),
    FeedError('http_status'),
    FeedError('http_403'),
    FeedError('http_404'),
    FeedError('login_expired'),
    FeedError('parse'),
    'malformed_xml',
])
def test_blog_feed_never_retries_non_transient_errors(non_transient):
    platform = {'id': 'blog', 'name': '博客', 'accounts': [
        {'handle': 'synth-blog', 'name': '合成博客', 'feed': 'https://example.test/rss.xml'},
    ]}
    opts = blogger_run.Options(pause=0)
    calls, sleeps = [], []

    def http(url):
        calls.append(url)
        if non_transient == 'malformed_xml':
            return b'<rss><broken'
        raise non_transient

    rows, items = blogger_run._fetch_feeds(platform, platform['accounts'], http, NOW.isoformat(), opts,
                                           lambda a: a['feed'], sleeps.append)
    assert len(calls) == 1
    assert sleeps == []
    assert rows[0]['status'] == 'error'
    assert items == []


@pytest.mark.parametrize('transient_exc', [
    FetchFailure('network'),
    FetchFailure('timeout'),
    TimeoutError('timed out'),
    ConnectionRefusedError('refused'),
])
def test_ingest_rss_retries_once_on_transient_network_errors(tmp_path, transient_exc):
    sources = [('tools', {'id': 'selfhst', 'name': 'selfh.st', 'type': 'feed', 'url': 'https://example.test/selfh.xml'})]
    floor = NOW - timedelta(days=14)

    # 首次失败，第二次成功 -> 最终 ok，总调用 === 2
    calls, sleeps = [], []

    def flaky_get(url, now):
        calls.append(url)
        if len(calls) == 1:
            raise transient_exc
        return SAMPLE_RSS

    items, statuses = ingest_core.remote_items(
        sources, NOW, floor, fetch=True, cache=tmp_path / 'c1', http_get=flaky_get, sleep=sleeps.append,
    )
    assert len(calls) == 2
    assert sleeps == [ingest_core.RETRY_BACKOFF_SECONDS]
    assert statuses[0]['status'] == 'ok' and len(items) == 1

    # 连续两次失败 -> 报错，总调用 === 2
    calls2, sleeps2 = [], []

    def always_fail(url, now):
        calls2.append(url)
        raise transient_exc

    items2, statuses2 = ingest_core.remote_items(
        sources, NOW, floor, fetch=True, cache=tmp_path / 'c2', http_get=always_fail, sleep=sleeps2.append,
    )
    assert len(calls2) == 2
    assert len(sleeps2) == 1
    assert statuses2[0]['status'] == 'error'
    assert statuses2[0]['error'] in ('network', 'timeout')
    assert items2 == []


@pytest.mark.parametrize('non_transient', [
    FetchFailure('blocked'),
    FetchFailure('http_status'),
    FetchFailure('rate_limited'),
    FetchFailure('login_expired'),
    FetchFailure('parse'),
    'malformed_xml',
])
def test_ingest_rss_never_retries_non_transient_errors(tmp_path, non_transient):
    sources = [('tools', {'id': 'selfhst', 'name': 'selfh.st', 'type': 'feed', 'url': 'https://example.test/selfh.xml'})]
    floor = NOW - timedelta(days=14)
    calls, sleeps = [], []

    def get(url, now):
        calls.append(url)
        if non_transient == 'malformed_xml':
            return b'<rss><broken'
        raise non_transient

    items, statuses = ingest_core.remote_items(
        sources, NOW, floor, fetch=True, cache=tmp_path / 'c3', http_get=get, sleep=sleeps.append,
    )
    assert len(calls) == 1
    assert sleeps == []
    assert statuses[0]['status'] == 'error'
    assert items == []


# ---------- 7. 电报平台混合状态聚合 ----------

def test_telegram_platform_mixed_ok_and_empty_suppresses_false_platform_alert(tmp_path):
    tg_accounts = [a['handle'] for p in load_bloggers()['platforms'] if p['id'] == 'telegram' for a in p['accounts']]
    assert len(tg_accounts) >= 19
    current = NOW.isoformat()
    old = (NOW - timedelta(days=3)).isoformat()

    # 场景 A：17 个 ok + 2 个 empty -> 顶层 telegram 为 ok（不误报平台级 issues），单账号透明保留 empty
    ok_handles = tg_accounts[:-2]
    empty_handles = tg_accounts[-2:]
    sources_a = [
        {'id': h, 'status': 'ok', 'count': 1, 'fetched_at': current, 'collection_ok': True}
        for h in ok_handles
    ] + [
        {'id': h, 'status': 'empty', 'count': 0, 'fetched_at': current, 'collection_ok': True}
        for h in empty_handles
    ]
    items_a = [
        {
            'id': f'{h}:1', 'kind': 'post', 'channel': None, 'source_id': h, 'source_name': h,
            'title': '合成电报帖', 'summary': '摘要', 'url': f'https://t.me/{h}/1',
            'published_at': current, 'fetched_at': current, 'lang': 'zh', 'translated': False,
            'blogger': {'platform': 'telegram', 'handle': h, 'display_name': h},
        }
        for h in ok_handles
    ]
    health_a = build_health([('ingest.json', {'sources': sources_a})], items_a, NOW)
    tg_a = next(r for r in health_a['sources'] if r['id'] == 'telegram')
    assert tg_a['status'] == 'ok'
    assert tg_a['reason'] is None
    assert tg_a['issue_since'] is None
    by_acc_a = {a['id']: a for a in tg_a['accounts']}
    assert all(by_acc_a[h]['status'] == 'ok' for h in ok_handles)
    assert all(by_acc_a[h]['status'] == 'empty' for h in empty_handles)

    # 端到端 builder.build() 验证 meta.json health_summary 不将 telegram 计为 issue
    in_dir, out_dir = tmp_path / 'in-a', tmp_path / 'site-a'
    in_dir.mkdir()
    all_news_sources = [
        {'id': s['id'], 'status': 'ok', 'count': 1, 'fetched_at': current}
        for c in load_channels()['channels'] for s in c['sources'] if s.get('enabled', True)
    ]
    all_news_items = [
        news_item(s['id'], c['slug'], 1, published_at=current)
        for c in load_channels()['channels'] for s in c['sources'] if s.get('enabled', True)
    ]
    all_blogger_platforms = [
        {
            'id': p['id'],
            'status': 'ok',
            'accounts': [
                {'handle': a['handle'], 'status': 'ok', 'last_ok_at': current, 'dump_at': current, 'count': 1, 'new': 1}
                for a in p['accounts']
            ],
        }
        for p in load_bloggers()['platforms'] if p['id'] != 'telegram'
    ]
    (in_dir / 'ingest.json').write_text(
        json.dumps(dict(envelope(all_news_items + items_a, 'ingest'), sources=all_news_sources + sources_a)),
        encoding='utf-8',
    )
    (in_dir / 'bloggers.json').write_text(
        json.dumps(dict(envelope([], 'bloggers'), platforms=all_blogger_platforms)),
        encoding='utf-8',
    )
    builder.build(out_dir, in_dir, now=NOW, web_dir=None, hot_archive_dir=tmp_path / 'hot')
    meta_a = json.loads((out_dir / 'data/meta.json').read_text(encoding='utf-8'))
    assert meta_a['health_summary']['issues'] == 0

    # 场景 B：全部启用账号均为 empty -> 顶层 telegram 为 empty
    sources_b = [
        {'id': h, 'status': 'empty', 'count': 0, 'fetched_at': current, 'collection_ok': True}
        for h in tg_accounts
    ]
    health_b = build_health([('ingest.json', {'sources': sources_b})], [], NOW)
    tg_b = next(r for r in health_b['sources'] if r['id'] == 'telegram')
    assert tg_b['status'] == 'empty'

    # 场景 C：混入 1 个真实异常（failed / stale / login_expired / not_configured / unknown）-> 顶层准确告警
    for kind, bad_row, expected_top in [
        ('failed', {'id': tg_accounts[0], 'status': 'error', 'collection_ok': False, 'fetched_at': current, 'last_ok_at': old}, 'failed'),
        ('stale', {'id': tg_accounts[0], 'status': 'ok', 'count': 1, 'fetched_at': old, 'collection_ok': True}, 'stale'),
        ('login_expired', {'id': tg_accounts[0], 'status': 'login_expired', 'fetched_at': current, 'last_ok_at': old}, 'login_expired'),
        ('not_configured', {'id': tg_accounts[0], 'status': 'not_fetched'}, 'not_configured'),
        ('unknown', {'id': tg_accounts[0], 'status': 'weird_status', 'fetched_at': current}, 'unknown'),
    ]:
        mixed_sources = [bad_row] + [
            {'id': h, 'status': 'ok', 'count': 1, 'fetched_at': current, 'collection_ok': True}
            for h in tg_accounts[1:-2]
        ] + [
            {'id': h, 'status': 'empty', 'count': 0, 'fetched_at': current, 'collection_ok': True}
            for h in tg_accounts[-2:]
        ]
        mixed_items = [
            {
                'id': f'{h}:1', 'kind': 'post', 'channel': None, 'source_id': h, 'source_name': h,
                'title': '合成电报帖', 'summary': '摘要', 'url': f'https://t.me/{h}/1',
                'published_at': current, 'fetched_at': current, 'lang': 'zh', 'translated': False,
                'blogger': {'platform': 'telegram', 'handle': h, 'display_name': h},
            }
            for h in tg_accounts[:-2]
        ]
        snap = build_health([('ingest.json', {'sources': mixed_sources})], mixed_items, NOW)
        tg_row = next(r for r in snap['sources'] if r['id'] == 'telegram')
        assert tg_row['status'] == expected_top, f'case {kind}: expected {expected_top}, got {tg_row["status"]}'


# ---------- 8. toodaylab 原有 retry_feed + http_5xx 契约零回归 ----------

def test_toodaylab_retry_feed_still_retries_http_5xx_once():
    blog_platform = next(p for p in load_bloggers()['platforms'] if p['id'] == 'blog')
    toodaylab = next(a for a in blog_platform['accounts'] if a['handle'] == 'toodaylab')
    assert toodaylab.get('retry_feed') is True
    opts = blogger_run.Options(pause=0)
    calls, sleeps = [], []

    def http_5xx_once(url):
        calls.append(url)
        if len(calls) == 1:
            raise FeedError('http_5xx')
        return SAMPLE_RSS

    rows, items = blogger_run._fetch_feeds(blog_platform, [toodaylab], http_5xx_once, NOW.isoformat(), opts,
                                           lambda a: a['feed'], sleeps.append)
    assert len(calls) == 2
    assert sleeps == [1]
    assert rows[0]['status'] == 'ok' and len(items) == 1
