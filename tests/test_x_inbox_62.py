"""X 收件包 62 号名单、宽容降级 + 最低覆盖底线与公网 x-handles.json 单点真源（item:851 PR-B）：只用合成数据。"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rebang.bloggers import run as runmod
from rebang.bloggers.run import Options, run
from rebang.bloggers.x_inbox import min_handle_coverage
from rebang.contract import schema
from rebang.contract.schema import ContractError, load_bloggers, validate_items_envelope
from rebang.site import builder as site_builder
from rebang.site.builder import build_bloggers, build_x_handles
from rebang.site.health import build_health

NOW = datetime(2026, 12, 1, 3, 50, tzinfo=timezone.utc)
X = next(p for p in load_bloggers()['platforms'] if p['id'] == 'x')
ALL = [a['handle'] for a in X['accounts']]
FIRST_16 = ALL[:16]
NEW_43 = ALL[16:59]
ADDED_7 = ['bcherny', 'steipete', 'karrisaarinen', 'emilkowalski_', 'randyloop', 'dylan522p', 'charliebilello']
ADDED_9 = ['poteto', 'addyosmani', 'thedankoe', 'demishassabis', 'ilyasut', 'drfeifei', 'darioamodei', 'hardmaru', 'fchollet']
FIXTURE = Path(__file__).parent / 'fixtures' / 'rebang' / 'bloggers' / 'x_inbox_v1'
AVATAR = 'https://pbs.twimg.com/profile_images/1/abc_normal.jpg'

# item:953 停用 3 个低质 X 号（59 + 7 = 66）+ item:964 新增 9 号 = 75 号名单
UPSTREAM_59 = '''karpathy simonw swyx emollick AndrewYNg sama lennysan paulg levelsio dotey op7418 vista8 Gorden_Sun
tualatrix lxfater turingou Khazix0918 yetone waylybaye Saccc_c Pluvio9yte HiTw93 gkxspace lifesinger Barret_China
canghe lijigang FuSheng_0306 oran_ge chunxiangai AlchainHust AI_Jasonyu huangyun_122 CuiMao xiaohu
dontbesilent yihui_indie fankaishuoai miles_mazy MaxForAI howie_serious turingbook bozhou_ai PandaTalk8
yangyi berryxia jinchenma_ai wadezone ZHO_ZHO_ZHO wshuyi gengdaJ luoleiorg tianyi starzq tspy ma_zhenyuan
Eejoylove rwayne xingjia520'''.split()
UPSTREAM_66 = UPSTREAM_59 + ADDED_7
UPSTREAM_75 = UPSTREAM_66 + ADDED_9


def post(pid, handle, minute=0, **extra):
    return dict(handle=handle, id=pid, published_at=f'2026-12-01T01:{minute:02d}:00Z', text=f'合成正文 {pid}',
                url=f'https://x.com/{handle}/status/{pid}', image_urls=[], **extra)


def collect(tmp_path, checked, posts=(), failed=(), now=NOW, previous=None, **extra_pkg):
    inbox = tmp_path / 'inbox'
    inbox.mkdir(parents=True, exist_ok=True)
    payload = dict(schema_version=1, generated_at='2026-12-01T03:10:00Z', checked_handles=list(checked),
                   failed_handles=list(failed), posts=list(posts), **extra_pkg)
    (inbox / 'x-posts-20261201T0300Z.json').write_text(json.dumps(payload), encoding='utf-8')
    envelope = run(('x',), now=now, previous=previous, opts=Options(x_inbox=inbox))
    assert validate_items_envelope(envelope) == []
    return envelope


def rows(envelope):
    return {a['handle']: a for a in envelope['platforms'][0]['accounts']}


def _patch_x_accounts(monkeypatch, accounts):
    cfg = {'platforms': [dict(X, accounts=list(accounts))]}
    schema._prepare_bloggers(cfg)
    monkeypatch.setattr(runmod, 'load_bloggers', lambda: cfg)
    return cfg


def test_roster_matches_upstream_list_and_retires_legacy_handles():
    assert ALL == UPSTREAM_75
    assert len(ALL) == 75 and ALL[:59] == UPSTREAM_59 and ALL[59:66] == ADDED_7 and ALL[66:] == ADDED_9
    assert 'inbox_legacy_handles' not in X
    # 43 个历史未核实显示名号回退为 handle；item:851 (+7) 与 item:964 (+9) 新增号具备实证显示名
    assert all(a['name'] == a['handle'] for a in X['accounts'] if a['handle'] in NEW_43)
    assert all(a['name'] and a['name'] != a['handle'] for a in X['accounts'] if a['handle'] in (*ADDED_7, *ADDED_9))


def test_full_69_package_puts_new_accounts_online(tmp_path):
    new = NEW_43[0]
    posts = [post('100', new, author={'avatar': AVATAR, 'verified': False}), post('101', 'karpathy')]
    envelope = collect(tmp_path, UPSTREAM_75, posts)
    got = rows(envelope)
    assert list(got) == ALL
    assert got[new]['status'] == 'ok' and got[new]['name'] == new
    # 没帖子的号是 empty，不是失败
    assert {got[h]['status'] for h in ALL if h not in (new, 'karpathy')} == {'empty'}
    assert envelope['platforms'][0]['status'] == 'ok'
    card = next(i for i in envelope['items'] if i['id'] == f'x-{new}:100')
    assert card['blogger']['display_name'] == new
    assert card['blogger']['avatar'] == 'https://pbs.twimg.com/profile_images/1/abc_400x400.jpg'
    assert card['url'] == f'https://x.com/{new}/status/100'

    site, pages = build_bloggers(envelope['items'], envelope['platforms'])
    x = next(p for p in site['platforms'] if p['id'] == 'x')
    assert len(x['accounts']) == 75
    entry = next(a for a in x['accounts'] if a['handle'] == new)
    assert entry['name'] == new and entry['status'] == 'ok' and entry['total'] == 1
    assert [p['id'] for p in pages[('x', entry['key'])]] == [f'x-{new}:100']

    health = build_health([('bloggers.json', envelope)], envelope['items'], NOW)
    hx = next(s for s in health['sources'] if s['id'] == 'x')
    assert hx['status'] == 'ok' and len(hx['accounts']) == 75
    assert {a['status'] for a in hx['accounts']} == {'ok'}


def test_new_account_keeps_ten_newest_posts(tmp_path):
    new = NEW_43[-1]
    posts = [post(str(200 + i), new, minute=i) for i in range(12)]
    envelope = collect(tmp_path, ALL, posts)
    assert rows(envelope)[new]['count'] == 10
    ids = [i['id'] for i in envelope['items'] if i['source_id'] == f'x-{new}']
    assert ids == [f'x-{new}:{200 + i}' for i in range(11, 1, -1)]


def test_failed_new_account_only_marks_itself(tmp_path):
    new = NEW_43[3]
    envelope = collect(tmp_path, [h for h in ALL if h != new], [post('1', 'simonw')], failed=[new])
    got = rows(envelope)
    assert got[new]['status'] == 'error' and got[new]['error'] == 'x_dump_error'
    assert got['simonw']['status'] == 'ok'


def test_legacy_16_fixture_is_rejected_against_69_roster_after_retiring_legacy():
    """退役 inbox_legacy_handles 后，16/75（21.3% < 70% 底线）残缺包必须被拒收。"""
    envelope = run(('x',), now=NOW, opts=Options(x_inbox=FIXTURE))
    got = rows(envelope)
    assert list(got) == ALL
    assert {r['error'] for r in got.values()} == {'x_inbox_invalid'}
    assert envelope['items'] == []


def test_62_plus_7_unsynced_keeps_62_online_and_marks_7_pending_sync(tmp_path):
    """item:964 真实上线场景：本仓 75 号、上游仍发旧 66 人包（88.0% >= 70%）→ 66 人照常入库，9 人标 pending_sync，下小时同步后全员上线。"""
    first = collect(tmp_path, UPSTREAM_66, [post('10', 'karpathy'), post('11', NEW_43[0])])
    got = rows(first)
    assert list(got) == UPSTREAM_75
    assert first['platforms'][0]['status'] == 'ok'
    assert got['karpathy']['status'] == 'ok' and got[NEW_43[0]]['status'] == 'ok'
    assert {got[h]['status'] for h in UPSTREAM_66 if h not in ('karpathy', NEW_43[0])} == {'empty'}
    for h in ADDED_9:
        assert got[h]['status'] == 'not_configured'
        assert got[h]['error'] == 'x_handle_pending_sync'
        assert got[h]['count'] == 0
    assert {i['id'] for i in first['items']} == {'x-karpathy:10', f'x-{NEW_43[0]}:11'}

    # 健康页明确标出 9 个新号待上游同步，66 个已有号保持 ok
    health = build_health([('bloggers.json', first)], first['items'], NOW)
    hx = next(s for s in health['sources'] if s['id'] == 'x')
    by_id = {a['id']: a for a in hx['accounts']}
    assert all(by_id[f'x-{h}']['status'] == 'ok' for h in UPSTREAM_66)
    for h in ADDED_9:
        assert by_id[f'x-{h}']['status'] == 'not_configured'
        assert by_id[f'x-{h}']['reason'] == '待上游采集盒同步名单'
    assert hx['status'] == 'not_configured'
    assert hx['reason'] == '待上游采集盒同步名单'

    # 下一小时上游同步了 75 人名单 → 9 个新号无缝上线
    later = NOW + timedelta(hours=1)
    inbox = tmp_path / 'inbox'
    payload = dict(schema_version=1, generated_at='2026-12-01T04:05:00Z',
                   checked_handles=UPSTREAM_75, failed_handles=[],
                   posts=[post('12', ADDED_9[0])])
    (inbox / 'x-posts-20261201T0400Z.json').write_text(json.dumps(payload), encoding='utf-8')
    second = run(('x',), now=later, previous=first, opts=Options(x_inbox=inbox))
    got2 = rows(second)
    assert got2[ADDED_9[0]]['status'] == 'ok'
    assert all(got2[h]['status'] in ('ok', 'empty') for h in UPSTREAM_75)
    assert {i['id'] for i in second['items']} == {'x-karpathy:10', f'x-{NEW_43[0]}:11', f'x-{ADDED_9[0]}:12'}


def test_repo_deleted_handles_in_package_ignored_with_stderr_count(tmp_path, monkeypatch, capsys):
    """PR-851-B 双向差集：本仓删号但上游未同步 → 忽略未知 handle 及其 posts、stderr 打一行诊断计次，绝不拒收整包。"""
    removed = [ALL[-2], ALL[-1]]
    kept_accounts = [a for a in X['accounts'] if a['handle'] not in removed]
    _patch_x_accounts(monkeypatch, kept_accounts)

    envelope = collect(
        tmp_path,
        checked=ALL,
        failed=['ghost_failed_1'],
        posts=[
            post('301', 'karpathy'),
            post('302', removed[0]),
            post('303', removed[1]),
        ],
    )
    got = rows(envelope)
    assert list(got) == [a['handle'] for a in kept_accounts]
    assert got['karpathy']['status'] == 'ok'
    assert envelope['platforms'][0]['status'] == 'ok'
    assert [i['id'] for i in envelope['items']] == ['x-karpathy:301']
    err = capsys.readouterr().err
    assert 'ignored 3 unknown handle(s) and 2 post(s)' in err


def test_coverage_floor_formula_and_exact_boundary(tmp_path):
    """最低覆盖率底线：len(matched) >= min(len(known), max(10, ceil(len(known)*0.7)))。"""
    assert min_handle_coverage(62) == 44
    assert min_handle_coverage(66) == 47
    assert min_handle_coverage(69) == 49
    assert min_handle_coverage(75) == 53
    assert min_handle_coverage(16) == 12
    assert min_handle_coverage(10) == 10
    assert min_handle_coverage(5) == 5
    assert min_handle_coverage(0) == 1

    # 刚好 53/75（>= 70% 底线）放行：53 个正常入库，22 个标 pending_sync
    ok_env = collect(tmp_path / 'at_floor', ALL[:49], [post('401', ALL[0])], failed=ALL[49:53])
    got_ok = rows(ok_env)
    assert got_ok[ALL[0]]['status'] == 'ok'
    assert all(got_ok[h]['status'] == 'error' and got_ok[h]['error'] == 'x_dump_error' for h in ALL[49:53])
    assert all(got_ok[h]['status'] == 'not_configured' and got_ok[h]['error'] == 'x_handle_pending_sync'
               for h in ALL[53:])

    # 52/75（< 70% 底线）仍整包拒收防残缺包
    bad_env = collect(tmp_path / 'below_floor', ALL[:52], [post('402', ALL[0])])
    got_bad = rows(bad_env)
    assert {r['error'] for r in got_bad.values()} == {'x_inbox_invalid'}
    assert bad_env['items'] == []


# ---------- 边界样本 ----------

@pytest.mark.parametrize('checked', [
    pytest.param([h.upper() for h in ALL], id='all-upper'),
    pytest.param([h.lower() for h in ALL], id='all-lower'),
    pytest.param(list(reversed(ALL)), id='reordered'),
])
def test_case_and_order_insensitive(tmp_path, checked):
    envelope = collect(tmp_path, checked, [post('9', 'HITW93')])
    assert envelope['platforms'][0]['status'] == 'ok'
    assert all(r['status'] in ('ok', 'empty') for r in rows(envelope).values())
    # 包里作者大小写不同也归到名册里的同一个人，卡片统一用名册写法
    card = envelope['items'][0]
    assert card['source_id'] == 'x-HiTw93' and card['url'] == 'https://x.com/HiTw93/status/9'


@pytest.mark.parametrize('checked,failed,posts', [
    pytest.param(ALL[:52], [], [], id='below-70pct-52-of-75'),
    pytest.param(FIRST_16, [], [], id='below-70pct-legacy-16'),
    pytest.param([f'unknown_{i}' for i in range(75)], [], [], id='matched-zero-all-unknown'),
    pytest.param(ALL, ['karpathy'], [], id='checked-failed-overlap'),
    pytest.param(ALL + ['unknown_x'], ['UNKNOWN_X'], [], id='unknown-checked-failed-overlap'),
    pytest.param(ALL + ['KARPATHY'], [], [], id='case-duplicate'),
    pytest.param(ALL + ['unknown_x', 'UNKNOWN_X'], [], [], id='unknown-case-duplicate'),
    pytest.param(ALL + ['bad-handle!'], [], [], id='invalid-handle-syntax'),
    pytest.param(ALL, [], [post('7', 'not_on_roster')], id='rogue-unchecked-author-post'),
    pytest.param(ALL, ['unknown_failed'], [post('7', 'unknown_failed')], id='failed-unknown-author-post'),
    pytest.param([], [], [], id='empty-coverage'),
])
def test_bad_coverage_and_hard_structure_rejects_whole_package(tmp_path, checked, failed, posts):
    envelope = collect(tmp_path, checked, posts, failed=failed)
    got = rows(envelope)
    assert list(got) == ALL
    assert {r['error'] for r in got.values()} == {'x_inbox_invalid'}
    assert envelope['items'] == []


def test_empty_posts_are_success(tmp_path):
    envelope = collect(tmp_path, ALL)
    assert envelope['platforms'][0]['status'] == 'empty'
    assert {r['status'] for r in rows(envelope).values()} == {'empty'}


@pytest.mark.parametrize('mutator', [
    pytest.param('schema_version', id='schema-version-not-1'),
    pytest.param('time_oob', id='timestamp-out-of-hour'),
    pytest.param('malformed_json', id='malformed-json'),
    pytest.param('bad_post_url', id='invalid-post-url'),
    pytest.param('post_for_unsynced', id='post-from-unsynced-known-handle'),
])
def test_hard_structural_guards_remain_strict(tmp_path, mutator):
    inbox = tmp_path / 'inbox'
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / 'x-posts-20261201T0300Z.json'
    if mutator == 'malformed_json':
        path.write_text('{not valid json', encoding='utf-8')
    else:
        payload = dict(schema_version=1, generated_at='2026-12-01T03:10:00Z',
                       checked_handles=list(ALL), failed_handles=[], posts=[post('501', 'karpathy')])
        if mutator == 'schema_version':
            payload['schema_version'] = 2
        elif mutator == 'time_oob':
            payload['generated_at'] = '2026-12-01T04:01:00Z'
        elif mutator == 'bad_post_url':
            payload['posts'][0]['url'] = 'https://evil.example/karpathy/status/501'
        elif mutator == 'post_for_unsynced':
            payload['checked_handles'] = ALL[:-1]
            payload['posts'] = [post('502', ALL[-1])]
        path.write_text(json.dumps(payload), encoding='utf-8')
    envelope = run(('x',), now=NOW, opts=Options(x_inbox=inbox))
    assert {r['error'] for r in rows(envelope).values()} == {'x_inbox_invalid'}
    assert envelope['items'] == []


# ---------- 公网单点真源 data/x-handles.json ----------

def test_build_x_handles_schema_and_zero_private_fields():
    doc = build_x_handles(NOW)
    assert set(doc) == {'schema', 'updated_at', 'count', 'handles'}
    assert doc['schema'] == 'rebang.x-handles/1'
    assert doc['updated_at'] == '2026-12-01T11:50:00+08:00'
    assert doc['count'] == 75
    assert doc['handles'] == UPSTREAM_75
    assert all(re.fullmatch(r'[A-Za-z0-9_]{1,15}', h) for h in doc['handles'])


@pytest.mark.parametrize('bad_accounts', [
    pytest.param([{'handle': ''}], id='empty'),
    pytest.param([{'handle': 'bad-dash'}], id='dash'),
    pytest.param([{'handle': 'a' * 16}], id='too-long-16'),
    pytest.param([{'handle': '中文号'}], id='non-ascii'),
    pytest.param([{'handle': 'has space'}], id='whitespace'),
    pytest.param([{'handle': 'karpathy'}, {'handle': 'KARPATHY'}], id='case-duplicate'),
])
def test_build_x_handles_rejects_invalid_or_duplicate_handles(bad_accounts):
    cfg = {'platforms': [{'id': 'x', 'accounts': bad_accounts}]}
    with pytest.raises(ContractError):
        build_x_handles(NOW, config=cfg)


def test_site_build_exports_public_x_handles_json(tmp_path):
    out = tmp_path / 'site-v11'
    site_builder.build(out, use_fixture=True, now=NOW)
    path = out / 'data' / 'x-handles.json'
    assert path.is_file()
    doc = json.loads(path.read_text(encoding='utf-8'))
    assert doc == build_x_handles(NOW)
    assert set(doc) == {'schema', 'updated_at', 'count', 'handles'}
    assert doc['count'] == 75 and doc['handles'] == UPSTREAM_75
