"""X 收件箱短他评降权单测（方向 A PR-1）：只用合成数据，零外部依赖。"""
import json
from datetime import UTC, datetime, timedelta

import pytest

from rebang.bloggers.run import Options, load_previous, run, write_atomic
from rebang.bloggers.x_inbox import _index_cache, _is_short_other_reply
from rebang.contract.schema import load_bloggers, validate_items_envelope

NOW = datetime(2026, 12, 1, 3, 50, tzinfo=UTC)
HANDLES = [a['handle'] for p in load_bloggers()['platforms'] if p['id'] == 'x' for a in p['accounts']]
COVER = 'https://pbs.twimg.com/amplify_video_thumb/1/img/cover.jpg'
MP4 = 'https://video.twimg.com/amplify_video/1/vid/avc1/720x720/clip.mp4'
IMG = 'https://pbs.twimg.com/media/synthetic_01.jpg'


def _row(pid, *, handle='karpathy', minutes_ago=0, text='合成正文', images=(), **extra):
    when = (NOW - timedelta(minutes=minutes_ago)).isoformat().replace('+00:00', 'Z')
    return dict(
        handle=handle,
        id=str(pid),
        published_at=when,
        text=text,
        url=f'https://x.com/{handle}/status/{pid}',
        image_urls=list(images),
        **extra,
    )


def _write_pkg(inbox, when, posts):
    inbox.mkdir(exist_ok=True)
    name = when.strftime('x-posts-%Y%m%dT%H00Z.json')
    payload = {
        'schema_version': 1,
        'generated_at': when.isoformat().replace('+00:00', 'Z'),
        'checked_handles': HANDLES,
        'failed_handles': [],
        'posts': list(posts),
    }
    (inbox / name).write_text(json.dumps(payload), encoding='utf-8')


def _ids_for(envelope, handle='karpathy'):
    prefix = f'x-{handle}:'
    return [it['id'].removeprefix(prefix) for it in envelope['items'] if it['id'].startswith(prefix)]


# ---------- 1. _is_short_other_reply 边界规则（中英文 eff_len、@mention、t.co、大小写） ----------

@pytest.mark.parametrize(
    ('handle', 'text', 'has_rich', 'reply_to', 'expected'),
    [
        # 原创（无 reply_to）永远 False
        ('karpathy', '哈哈', False, None, False),
        ('karpathy', 'ok', False, {}, False),
        # 自回复（含大小写不同）永远 False
        ('karpathy', '继续补充', False, {'handle': 'karpathy'}, False),
        ('karpathy', 'thread 2/5', False, {'handle': 'KARPATHY'}, False),
        ('AndrewYNg', 'short self', False, {'handle': 'andrewyng'}, False),
        # 带媒体或引用永远 False
        ('karpathy', '@other 嗯', True, {'handle': 'other'}, False),
        # 纯英文 120 / 121 精确边界
        ('karpathy', 'a' * 120, False, {'handle': 'other'}, True),
        ('karpathy', 'a' * 121, False, {'handle': 'other'}, False),
        # 纯中文 60 字 (eff_len=120) / 61 字 (eff_len=122) 精确边界
        ('karpathy', '字' * 60, False, {'handle': 'other'}, True),
        ('karpathy', '字' * 61, False, {'handle': 'other'}, False),
        # 中英文混合：30 汉字(60) + 60 英文(60) = 120 vs +61 = 121
        ('karpathy', '字' * 30 + 'a' * 60, False, {'handle': 'other'}, True),
        ('karpathy', '字' * 30 + 'a' * 61, False, {'handle': 'other'}, False),
        # 行首多个 @mention + 尾部 t.co 短链剥离后仍按 120/121 精确判定
        ('karpathy', '@alice @bob_1  ' + 'a' * 120 + ' https://t.co/AbCd1234', False, {'handle': 'alice'}, True),
        ('karpathy', '@alice @bob_1  ' + 'a' * 121 + ' https://t.co/AbCd1234', False, {'handle': 'alice'}, False),
        ('karpathy', '@alice\n' + '字' * 60 + 'https://t.co/XyZ9 https://t.co/Zz12', False, {'handle': 'alice'}, True),
        ('karpathy', '@alice @bob', False, {'handle': 'alice'}, True),
        ('karpathy', '@alice https://t.co/onlylink', False, {'handle': 'alice'}, True),
    ],
)
def test_is_short_other_reply_boundaries(handle, text, has_rich, reply_to, expected):
    assert _is_short_other_reply(handle, text, has_rich, reply_to) is expected


# ---------- 2. 10 条更新的短他评挤占场景：高价值内容稳居前排、零误杀 ----------

def test_short_other_replies_cannot_crowd_out_substantive_posts(tmp_path):
    inbox = tmp_path / 'inbox'
    # 5 条较旧的高价值帖（原创、自回复、带图他评、带视频他评、带引用他评、>120 长他评 = 共 6 条）
    substantive = [
        _row('101', minutes_ago=600, text='原创长帖：完整架构复盘'),
        _row('102', minutes_ago=500, text='2/ 补充线程结论', reply_to={'id': '101', 'handle': 'KARPATHY'}),
        _row('103', minutes_ago=400, text='@alice 看图', images=[IMG], reply_to={'id': '9', 'handle': 'alice'}),
        _row(
            '104',
            minutes_ago=350,
            text='@alice 视频演示',
            media=[{'type': 'video', 'preview_url': COVER, 'url': MP4}],
            reply_to={'id': '9', 'handle': 'alice'},
        ),
        _row(
            '105',
            minutes_ago=300,
            text='@alice 同意',
            quote={'id': '88', 'handle': 'bob', 'text': '被引用观点'},
            reply_to={'id': '9', 'handle': 'alice'},
        ),
        _row(
            '106',
            minutes_ago=250,
            text='@alice @bob ' + '这是一段很有信息量的深度技术回复内容。' * 4,
            reply_to={'id': '9', 'handle': 'alice'},
        ),
    ]
    # 10 条更新的短他评（minutes_ago=11..20，均早于包时间），若无降权会把上面 6 条全部挤出 limit=10 窗口
    chitchat = [
        _row(str(200 + i), minutes_ago=20 - i, text=f'@user{i} 哈哈是的', reply_to={'id': str(900 + i), 'handle': f'user{i}'})
        for i in range(10)
    ]
    _write_pkg(inbox, NOW - timedelta(minutes=10), substantive + chitchat)

    envelope = run(('x',), now=NOW, opts=Options(x_inbox=inbox, limit=10))
    assert validate_items_envelope(envelope) == []
    got = _ids_for(envelope, 'karpathy')
    assert len(got) == 10
    # 前 6 位必须是全部 6 条高价值帖（按发布时间新→旧），后 4 位由最新 4 条短他评兜底填满
    assert got[:6] == ['106', '105', '104', '103', '102', '101']
    assert got[6:] == ['209', '208', '207', '206']


# ---------- 3. 仅含短他评的低频账号仍正常兜底返回、不空号 ----------

def test_quiet_account_with_only_short_other_replies_is_not_emptied(tmp_path):
    inbox = tmp_path / 'inbox'
    posts = [
        _row('301', handle='simonw', minutes_ago=30, text='@other 谢谢', reply_to={'id': '1', 'handle': 'other'}),
        _row('302', handle='simonw', minutes_ago=10, text='@other 好的', reply_to={'id': '2', 'handle': 'other'}),
    ]
    _write_pkg(inbox, NOW - timedelta(minutes=5), posts)

    envelope = run(('x',), now=NOW, opts=Options(x_inbox=inbox, limit=10))
    assert validate_items_envelope(envelope) == []
    assert _ids_for(envelope, 'simonw') == ['302', '301']
    acc = next(a for a in envelope['platforms'][0]['accounts'] if a['handle'] == 'simonw')
    assert acc['status'] == 'ok' and acc['count'] == 2


# ---------- 4. 历史缓存 _index_cache() 同步打 priority，首轮立即让缓存原创顶掉新短他评 ----------

def test_index_cache_assigns_priority_and_evicts_cached_chitchat(tmp_path):
    handles = {'karpathy': 'karpathy'}
    cached_items = [
        {
            'id': 'x-karpathy:401',
            'body': '@other 哈哈',
            'published_at': '2026-12-01T03:00:00+08:00',
            'x_published_at': '2026-11-30T19:00:00+00:00',
            'x_package_at': '2026-12-01T02:00:00+00:00',
            'blogger': {'handle': 'karpathy', 'reply_to': {'handle': 'other', 'url': 'https://x.com/other/status/1'}},
        },
        {
            'id': 'x-karpathy:402',
            'body': '历史缓存里的原创长帖',
            'published_at': '2026-11-30T10:00:00+08:00',
            'x_published_at': '2026-11-30T02:00:00+00:00',
            'x_package_at': '2026-12-01T02:00:00+00:00',
            'blogger': {'handle': 'karpathy'},
        },
        {
            'id': 'x-karpathy:403',
            'body': '@KARPATHY 自回复缓存',
            'published_at': '2026-11-30T11:00:00+08:00',
            'x_published_at': '2026-11-30T03:00:00+00:00',
            'x_package_at': '2026-12-01T02:00:00+00:00',
            'blogger': {'handle': 'karpathy', 'reply_to': {'handle': 'KARPATHY', 'url': 'https://x.com/karpathy/status/402'}},
        },
        {
            'id': 'x-karpathy:404',
            'body': '@other 带图缓存',
            'image': {'url': IMG},
            'published_at': '2026-11-30T12:00:00+08:00',
            'x_published_at': '2026-11-30T04:00:00+00:00',
            'x_package_at': '2026-12-01T02:00:00+00:00',
            'blogger': {'handle': 'karpathy', 'reply_to': {'handle': 'other', 'url': 'https://x.com/other/status/2'}},
        },
    ]
    indexed = _index_cache(cached_items, handles)
    assert indexed['401'].priority == 0
    assert indexed['402'].priority == 1
    assert indexed['403'].priority == 1
    assert indexed['404'].priority == 1

    # 端到端验证：上一轮缓存含 1 条老原创 + 2 条短他评，本轮又来 3 条新短他评，limit=3 时老原创仍稳居第 1 位
    inbox = tmp_path / 'inbox'
    t1 = NOW - timedelta(hours=2)
    _write_pkg(inbox, t1, [
        _row('501', minutes_ago=300, text='上一轮的原创帖'),
        _row('502', minutes_ago=180, text='@a 嗯嗯', reply_to={'id': '1', 'handle': 'a'}),
        _row('503', minutes_ago=170, text='@b 哈哈', reply_to={'id': '2', 'handle': 'b'}),
    ])
    prev_env = run(('x',), now=t1 + timedelta(minutes=10), opts=Options(x_inbox=inbox, limit=3))
    prev_path = tmp_path / 'prev.json'
    write_atomic(prev_path, prev_env)

    # 下一小时收件箱仅来 3 条更新的短他评（删除旧包，迫使 501/502/503 来自 previous 缓存）
    for f in inbox.glob('*.json'):
        f.unlink()
    _write_pkg(inbox, NOW - timedelta(minutes=5), [
        _row('601', minutes_ago=30, text='@c 确实', reply_to={'id': '3', 'handle': 'c'}),
        _row('602', minutes_ago=20, text='@d 同意', reply_to={'id': '4', 'handle': 'd'}),
        _row('603', minutes_ago=10, text='@e 666', reply_to={'id': '5', 'handle': 'e'}),
    ])
    next_env = run(('x',), now=NOW, previous=load_previous(prev_path), opts=Options(x_inbox=inbox, limit=3))
    assert validate_items_envelope(next_env) == []
    assert _ids_for(next_env, 'karpathy') == ['501', '603', '602']
