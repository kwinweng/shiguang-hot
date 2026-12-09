"""X 收件包从 16 个号扩到 62 个（过渡期新旧两份名单都认）：只用合成数据。"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rebang.bloggers.run import Options, run
from rebang.contract import schema
from rebang.contract.schema import ContractError, load_bloggers, validate_items_envelope
from rebang.site.builder import build_bloggers
from rebang.site.health import build_health

NOW = datetime(2026, 12, 1, 3, 50, tzinfo=timezone.utc)
X = next(p for p in load_bloggers()['platforms'] if p['id'] == 'x')
ALL = [a['handle'] for a in X['accounts']]
LEGACY = list(X['inbox_legacy_handles'])
NEW = [h for h in ALL if h not in LEGACY]
FIXTURE = Path(__file__).parent / 'fixtures' / 'rebang' / 'bloggers' / 'x_inbox_v1'
AVATAR = 'https://pbs.twimg.com/profile_images/1/abc_normal.jpg'

# 上游 downstream-change-62.md 的原样名单（大小写以上游为准）
UPSTREAM_62 = '''karpathy simonw swyx emollick AndrewYNg sama lennysan paulg levelsio dotey op7418 vista8 Gorden_Sun
tualatrix lxfater turingou Khazix0918 yetone waylybaye Saccc_c Pluvio9yte HiTw93 gkxspace lifesinger Barret_China
canghe lijigang FuSheng_0306 oran_ge chunxiangai AlchainHust AI_Jasonyu huangyun_122 CuiMao xiaohu liyue_ai
AYi_AInotes dontbesilent yihui_indie fankaishuoai miles_mazy MaxForAI howie_serious turingbook bozhou_ai PandaTalk8
yangyi berryxia jinchenma_ai wadezone ZHO_ZHO_ZHO wshuyi 0xlangeai gengdaJ luoleiorg tianyi starzq tspy ma_zhenyuan
Eejoylove rwayne xingjia520'''.split()


def post(pid, handle, minute=0, **extra):
    return dict(handle=handle, id=pid, published_at=f'2026-12-01T01:{minute:02d}:00Z', text=f'合成正文 {pid}',
                url=f'https://x.com/{handle}/status/{pid}', image_urls=[], **extra)


def collect(tmp_path, checked, posts=(), failed=(), now=NOW, previous=None):
    inbox = tmp_path / 'inbox'
    inbox.mkdir(exist_ok=True)
    payload = dict(schema_version=1, generated_at='2026-12-01T03:10:00Z', checked_handles=list(checked),
                   failed_handles=list(failed), posts=list(posts))
    (inbox / 'x-posts-20261201T0300Z.json').write_text(json.dumps(payload), encoding='utf-8')
    envelope = run(('x',), now=now, previous=previous, opts=Options(x_inbox=inbox))
    assert validate_items_envelope(envelope) == []
    return envelope


def rows(envelope):
    return {a['handle']: a for a in envelope['platforms'][0]['accounts']}


def test_roster_matches_upstream_list_exactly():
    assert ALL == UPSTREAM_62
    assert len(ALL) == 62 and len(NEW) == 46 and LEGACY == ALL[:16]
    # 新号没核实过显示名：回退为 handle，不编名字
    assert all(a['name'] == a['handle'] for a in X['accounts'] if a['handle'] in NEW)


def test_full_62_package_puts_new_accounts_online(tmp_path):
    new = NEW[0]
    posts = [post('100', new, author={'avatar': AVATAR, 'verified': False}), post('101', 'karpathy')]
    envelope = collect(tmp_path, UPSTREAM_62, posts)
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
    assert len(x['accounts']) == 62
    entry = next(a for a in x['accounts'] if a['handle'] == new)
    assert entry['name'] == new and entry['status'] == 'ok' and entry['total'] == 1
    assert [p['id'] for p in pages[('x', entry['key'])]] == [f'x-{new}:100']

    health = build_health([('bloggers.json', envelope)], envelope['items'], NOW)
    hx = next(s for s in health['sources'] if s['id'] == 'x')
    assert hx['status'] == 'ok' and len(hx['accounts']) == 62
    assert {a['status'] for a in hx['accounts']} == {'ok'}


def test_new_account_keeps_ten_newest_posts(tmp_path):
    new = NEW[-1]
    posts = [post(str(200 + i), new, minute=i) for i in range(12)]
    envelope = collect(tmp_path, ALL, posts)
    assert rows(envelope)[new]['count'] == 10
    ids = [i['id'] for i in envelope['items'] if i['source_id'] == f'x-{new}']
    assert ids == [f'x-{new}:{200 + i}' for i in range(11, 1, -1)]


def test_failed_new_account_only_marks_itself(tmp_path):
    new = NEW[3]
    envelope = collect(tmp_path, [h for h in ALL if h != new], [post('1', 'simonw')], failed=[new])
    got = rows(envelope)
    assert got[new]['status'] == 'error' and got[new]['error'] == 'x_dump_error'
    assert got['simonw']['status'] == 'ok'


def test_legacy_16_package_still_accepted_and_hides_new_accounts(tmp_path):
    envelope = collect(tmp_path, LEGACY, [post('1', 'dotey')])
    got = rows(envelope)
    assert list(got) == LEGACY
    assert got['dotey']['status'] == 'ok'
    # 名单里有 62 个，但最新包只覆盖旧 16 个：新号不出行也不算失败
    site, _ = build_bloggers(envelope['items'], envelope['platforms'])
    x = next(p for p in site['platforms'] if p['id'] == 'x')
    assert not any('status' in a for a in x['accounts'] if a['handle'] in NEW)


def test_existing_fixture_output_unchanged():
    envelope = run(('x',), now=NOW, opts=Options(x_inbox=FIXTURE))
    got = json.dumps(envelope, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
    assert got == (FIXTURE / 'expected-bloggers.json').read_text(encoding='utf-8')


def test_upgrade_from_legacy_to_62_package(tmp_path):
    first = collect(tmp_path, LEGACY, [post('1', 'dotey')])
    later = NOW + timedelta(hours=1)
    inbox = tmp_path / 'inbox'
    payload = dict(schema_version=1, generated_at='2026-12-01T04:05:00Z', checked_handles=ALL,
                   failed_handles=[], posts=[post('2', NEW[5])])
    (inbox / 'x-posts-20261201T0400Z.json').write_text(json.dumps(payload), encoding='utf-8')
    envelope = run(('x',), now=later, previous=first, opts=Options(x_inbox=inbox))
    got = rows(envelope)
    assert list(got) == ALL
    assert got[NEW[5]]['status'] == 'ok' and got['dotey']['status'] == 'ok'
    assert {i['id'] for i in envelope['items']} == {'x-dotey:1', f'x-{NEW[5]}:2'}


# ---------- 边界样本 ----------

@pytest.mark.parametrize('checked', [
    pytest.param([h.upper() for h in ALL], id='all-upper'),
    pytest.param([h.lower() for h in ALL], id='all-lower'),
    pytest.param([h.swapcase() for h in LEGACY], id='legacy-swapcase'),
    pytest.param(list(reversed(ALL)), id='reordered'),
])
def test_case_and_order_insensitive(tmp_path, checked):
    envelope = collect(tmp_path, checked, [post('9', 'HITW93')] if len(checked) == 62 else [])
    assert envelope['platforms'][0]['status'] in ('ok', 'empty')
    assert all(r['status'] in ('ok', 'empty') for r in rows(envelope).values())
    if len(checked) == 62:
        # 包里作者大小写不同也归到名册里的同一个人，卡片统一用名册写法
        card = envelope['items'][0]
        assert card['source_id'] == 'x-HiTw93' and card['url'] == 'https://x.com/HiTw93/status/9'


@pytest.mark.parametrize('checked,failed,posts', [
    pytest.param(ALL[:-1], [], [], id='61-missing-one'),
    pytest.param(ALL + ['someone_else'], [], [], id='63-unknown-extra'),
    pytest.param(LEGACY + [NEW[0]], [], [], id='legacy-plus-one'),
    pytest.param(LEGACY[:-1], [], [], id='legacy-minus-one'),
    pytest.param(ALL, ['karpathy'], [], id='checked-failed-overlap'),
    pytest.param(ALL + ['KARPATHY'], [], [], id='case-duplicate'),
    pytest.param(ALL, [], [post('7', 'not_on_roster')], id='unknown-author-post'),
    pytest.param(LEGACY, [], [post('7', NEW[0])], id='new-author-in-legacy-package'),
    pytest.param([], [], [], id='empty-coverage'),
])
def test_bad_coverage_rejects_whole_package(tmp_path, checked, failed, posts):
    envelope = collect(tmp_path, checked, posts, failed=failed)
    got = rows(envelope)
    assert list(got) == ALL
    assert {r['error'] for r in got.values()} == {'x_inbox_invalid'}
    assert envelope['items'] == []


def test_empty_posts_are_success(tmp_path):
    envelope = collect(tmp_path, ALL)
    assert envelope['platforms'][0]['status'] == 'empty'
    assert {r['status'] for r in rows(envelope).values()} == {'empty'}


def test_contract_rejects_bad_legacy_list(monkeypatch):
    def check(legacy):
        config = {'platforms': [{'id': 'x', 'accounts': [{'handle': 'Ab'}, {'handle': 'cd', 'name': 'C'}],
                                 'inbox_legacy_handles': legacy}]}
        schema._prepare_bloggers(config)
        return config
    assert check(['ab'])['platforms'][0]['accounts'][0]['name'] == 'Ab'
    with pytest.raises(ContractError):
        check(['zz'])
    with pytest.raises(ContractError):
        check(['Ab', 'AB'])
