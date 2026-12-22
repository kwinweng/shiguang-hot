"""PR 1B-2 微博热评只读抓取 + 保守控流缓存 + 逐条评论翻译闸门 + 纯表情短评转发回归单元测试与红队边界测试。"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rebang.archive import build as archive_build
from rebang.bloggers import run as runmod
from rebang.bloggers import weibo as weibo_mod
from rebang.bloggers.common import BODY_CHARS, clip, comment_translation_input, translate_comments
from rebang.chinese_news import site_item, text_gate_state
from rebang.contract.schema import validate_item
from rebang.site import builder as site_builder
from rebang.translate import Cache, Translator

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=BEIJING)
FX_WB = Path(__file__).parent / 'fixtures' / 'rebang' / 'weibo'
WB_COOKIE = 'SUB=FAKE-1B2-COOKIE; SUBP=FAKE'


def _load_fixture(name: str) -> dict:
    return json.loads((FX_WB / name).read_text(encoding='utf-8'))


def _weibo_platform(handles=('1560906700', '2169039837', '1233486457', '5566778899')):
    return {
        'id': 'weibo',
        'name': '微博',
        'login': True,
        'accounts': [{'handle': h, 'uid': h, 'name': f'博主{h}'} for h in handles],
    }


def _weibo_post(post_id: str, mid: str, *, uid: str = '1560906700', text: str = '合成中文微博正文。',
                comments_count: int = 12, age_hours: float = 2.0, rt: dict | None = None):
    moment = NOW - timedelta(hours=age_hours)
    created = moment.strftime('%a %b %d %H:%M:%S %z %Y')
    row = {
        'idstr': post_id,
        'mblogid': mid,
        'created_at': created,
        'text_raw': text,
        'isLongText': False,
        'user': {
            'idstr': uid,
            'screen_name': f'测试博主{uid[-4:]}',
            'verified': True,
        },
        'attitudes_count': 88,
        'comments_count': comments_count,
        'reposts_count': 6,
    }
    if rt is not None:
        row['retweeted_status'] = rt
    return row


# ---------- 1. 真实脱敏 Fixture 解析：20->10 截断、赞数降序稳定排序、text_raw 优先、无防盗链头像 ----------

def test_parse_real_sanitized_fixtures_truncation_sort_and_no_avatar():
    """红队边界 1：2 份真实脱敏 buildComments fixture 离线验证：20 条截断 10 条、like_counts 降序稳定排序、text_raw 清洗、忽略楼中楼、不写 avatar。"""
    full = _load_fixture('buildComments-5373596746648722.sanitized.json')
    empty = _load_fixture('buildComments-5373139450069251-empty.sanitized.json')

    assert len(full['data']) == 20
    parsed = weibo_mod.parse_comments(full)
    assert len(parsed) == 10
    assert [c['like'] for c in parsed] == [147, 115, 37, 23, 13, 5, 4, 2, 2, 1]
    # 同赞稳定排序：like=2 保持原顺序（评论用户14 先于 评论用户18）
    two_likes = [c['display_name'] for c in parsed if c['like'] == 2]
    assert two_likes == ['评论用户14', '评论用户18']
    # text_raw 优先，绝无 <img> / <a> HTML 残留
    for c in parsed:
        assert '<img' not in c['text'] and '<a ' not in c['text']
        assert 'avatar' not in c
        assert 'comments' not in c
        assert c['handle'].isdigit()
        assert c['published_at'].endswith('+08:00')
    assert parsed[0]['text'] == '女鬼直播，在线刷纸火箭'
    # [求饶] 不在表情表里，但 HTML 版正文是 <img alt="[求饶]">（确认是表情）：删掉，不留代码
    assert parsed[4]['text'] == '请问怎么判断这是AI'

    # 空评论回包（缺少 filter_group 字段）安全返回 []
    assert 'filter_group' not in empty
    assert weibo_mod.parse_comments(empty) == []

    # 缺失 text_raw 时回退清洗 text 中的 HTML 标签
    fallback_payload = {
        'ok': 1,
        'data': [{
            'idstr': '101',
            'created_at': 'Mon Dec 07 21:10:17 +0800 2026',
            'like_counts': 9,
            'text': '回复<a href="/n/u">@甲</a>:很赞<img alt="[doge]" src="https://face.t.sinajs.cn/x.png"/>',
            'user': {'idstr': '9001', 'screen_name': '兜底用户', 'avatar_hd': 'https://tvax1.sinaimg.cn/av.jpg'},
        }],
    }
    fb = weibo_mod.parse_comments(fallback_payload)
    assert len(fb) == 1
    assert '<a' not in fb[0]['text'] and '<img' not in fb[0]['text']
    assert '很赞' in fb[0]['text'] and 'avatar' not in fb[0]


# ---------- 2. 错误绝对隔离（ok≠1 / 403 / 非JSON / 429 / 网络 / 畸形 data）与 6h 冷却 ----------

@pytest.mark.parametrize('failure_mode', [
    'ok_not_1',
    'http_403_login_expired',
    'non_json',
    'rate_limit_429',
    'network',
    'bad_data_type',
    'cross_origin_redirect',
])
def test_build_comments_error_isolated_never_triggers_login_expired_and_cools_down(tmp_path, failure_mode):
    """红队边界 2：buildComments 遇 ok≠1 / 403 / 非JSON / 429 / 网络 / 畸形回包 / 跨域跳转，绝不判全平台 login_expired、不丢主帖、不中断其余账号，并记录 6h fetched_at 冷却。"""
    p1 = _weibo_post('5373596746648722', 'Post1', uid='1560906700', comments_count=67)
    p2 = _weibo_post('5373596746648723', 'Post2', uid='1560906700', comments_count=20, age_hours=3.0)
    p3 = _weibo_post('5373596746648724', 'Post3', uid='2169039837', comments_count=15, age_hours=1.5)
    calls = []

    def fake_get(url, cookie):
        calls.append(url)
        if '/mymblog?' in url:
            if 'uid=1560906700' in url:
                return {'ok': 1, 'data': {'list': [p1, p2]}}
            return {'ok': 1, 'data': {'list': [p3]}}
        if '/ajax/statuses/buildComments?' in url:
            if failure_mode == 'ok_not_1':
                return {'ok': 0, 'msg': 'comments closed'}
            if failure_mode == 'http_403_login_expired':
                raise weibo_mod.WeiboError('login_expired')
            if failure_mode == 'non_json':
                return '<html>visitor</html>'
            if failure_mode == 'rate_limit_429':
                raise weibo_mod.WeiboError('http_429')
            if failure_mode == 'network':
                raise weibo_mod.WeiboError('network')
            if failure_mode == 'bad_data_type':
                return {'ok': 1, 'data': 'not-a-list'}
            raise weibo_mod.WeiboError('redirect_blocked')
        raise AssertionError(f'unexpected url: {url}')

    plat = _weibo_platform(('1560906700', '2169039837'))
    cookie_path = tmp_path / 'weibo-cookie.txt'
    cookie_path.write_text(WB_COOKIE + '\n', encoding='utf-8')
    os.chmod(cookie_path, 0o600)
    out_dir = tmp_path / 'wb-out'
    opts = runmod.Options(weibo_cookie_file=str(cookie_path), weibo_output=str(out_dir), pause=0.1)
    opts.weibo_get = fake_get

    slept = []
    rows, items = runmod._platform_weibo(plat, None, NOW.isoformat(), opts, slept.append, now=NOW)
    # 两个账号均 ok，主帖 100% 完整，绝不判 login_expired
    assert [r['status'] for r in rows] == ['ok', 'ok']
    assert len(items) == 3
    assert all(validate_item(it) == [] for it in items)
    # buildComments 失败一次即中止本轮其余热评补抓
    assert sum('/buildComments?' in u for u in calls) == 1
    assert slept and min(slept) >= 3.0

    # 独立缓存 comments-cache.json 已落盘并记录失败帖 fetched_at
    cpath = out_dir / 'comments-cache.json'
    assert cpath.is_file()
    cached = weibo_mod.load_comments_cache(cpath)
    assert '5373596746648722' in cached
    assert cached['5373596746648722']['fetched_at'] == int(NOW.timestamp())
    assert cached['5373596746648722']['comments'] == []
    assert 'FAKE-1B2-COOKIE' not in cpath.read_text(encoding='utf-8')

    # 30 分钟后（6h 冷却内）重跑：跳过 Post1，仅尝试 Post2
    calls_30m = []

    def get_30m(url, cookie):
        calls_30m.append(url)
        if 'id=5373596746648722' in url:
            raise AssertionError('6h 冷却期内不得重抓失败帖')
        return _load_fixture('buildComments-5373596746648722.sanitized.json')

    weibo_mod.fetch_comments(
        [p1, p2], plat['accounts'][0], WB_COOKIE, get=get_30m, sleep=lambda _: None,
        cache=cached, budget=weibo_mod.CommentsBudget(), now=NOW + timedelta(minutes=30),
    )
    assert len(calls_30m) == 1 and 'id=5373596746648723' in calls_30m[0]

    # 7 小时后（超过 6h TTL）：允许重抓 Post1 并成功写入 10 条热评
    calls_7h = []

    def get_7h(url, cookie):
        calls_7h.append(url)
        return _load_fixture('buildComments-5373596746648722.sanitized.json')

    weibo_mod.fetch_comments(
        [p1], plat['accounts'][0], WB_COOKIE, get=get_7h, sleep=lambda _: None,
        cache=cached, budget=weibo_mod.CommentsBudget(), now=NOW + timedelta(hours=7),
    )
    assert len(calls_7h) == 1 and 'id=5373596746648722' in calls_7h[0]
    assert len(cached['5373596746648722']['comments']) == 10


def test_build_comments_refresh_failure_preserves_stale_cached_comments_and_sets_cooldown():
    """红队边界 3：过期缓存刷新遇瞬时错误时保留旧热评并写入新 fetched_at 6h 冷却，不清空已有有效热评。"""
    p1 = _weibo_post('5373596746648722', 'Post1', comments_count=67)
    old_ts = int((NOW - timedelta(hours=8)).timestamp())
    cache = {
        '5373596746648722': {
            'fetched_at': old_ts,
            'comments': [{'handle': '9000000001', 'display_name': '老热评', 'text': '历史热评内容', 'like': 50}],
        },
    }

    def fail_get(url, cookie):
        raise weibo_mod.WeiboError('http_429')

    budget = weibo_mod.CommentsBudget()
    weibo_mod.fetch_comments([p1], {'handle': '1560906700', 'uid': '1560906700'}, WB_COOKIE,
                             get=fail_get, sleep=lambda _: None, cache=cache, budget=budget, now=NOW)
    assert budget.aborted is True
    assert cache['5373596746648722']['fetched_at'] == int(NOW.timestamp())
    assert cache['5373596746648722']['comments'][0]['text'] == '历史热评内容'


# ---------- 3. 保守控流预算（每账号 2 / 全局 6 / ≥3s 间隔 / 48h 窗口 / 0 评论跳过 / 400 帖裁剪） ----------

def test_comments_budget_per_account_2_global_6_window_48h_and_cache_cap_400(tmp_path):
    """红队边界 4：严格验证每账号 ≤2 帖、全局 ≤6 帖、pause ≥3.0s、跳过 0 评论和 >48h 旧帖、缓存 400 帖裁剪与空回包 6h 冷却。"""
    plat = _weibo_platform(('100001', '100002', '100003', '100004'))
    full_fx = _load_fixture('buildComments-5373596746648722.sanitized.json')
    empty_fx = _load_fixture('buildComments-5373139450069251-empty.sanitized.json')

    by_uid = {
        '100001': [
            _weibo_post('11001', 'A1', uid='100001', comments_count=0, age_hours=1.0),     # 0 评论 -> 跳过
            _weibo_post('11002', 'A2', uid='100001', comments_count=10, age_hours=50.0),   # >48h -> 跳过
            _weibo_post('11003', 'A3', uid='100001', comments_count=20, age_hours=2.0),    # 命中 #1
            _weibo_post('11004', 'A4', uid='100001', comments_count=15, age_hours=4.0),    # 命中 #2（空回包）
            _weibo_post('11005', 'A5', uid='100001', comments_count=30, age_hours=6.0),    # 超出每账号 2 帖 -> 跳过
        ],
        '100002': [
            _weibo_post('22001', 'B1', uid='100002', comments_count=12, age_hours=1.0),    # 命中 #3
            _weibo_post('22002', 'B2', uid='100002', comments_count=12, age_hours=2.0),    # 命中 #4
            _weibo_post('22003', 'B3', uid='100002', comments_count=12, age_hours=3.0),    # 超每账号 2
        ],
        '100003': [
            _weibo_post('33001', 'C1', uid='100003', comments_count=12, age_hours=1.0),    # 命中 #5
            _weibo_post('33002', 'C2', uid='100003', comments_count=12, age_hours=2.0),    # 命中 #6（达全局 6 上限）
        ],
        '100004': [
            _weibo_post('44001', 'D1', uid='100004', comments_count=12, age_hours=1.0),    # 全局 6 已满 -> 跳过
        ],
    }

    cmt_calls, naps = [], []

    def fake_get(url, cookie):
        if '/buildComments?' in url:
            cmt_calls.append(url)
            if 'id=11004' in url:
                return empty_fx
            return full_fx
        raise AssertionError(url)

    budget = weibo_mod.CommentsBudget()
    cache = {}
    for acc in plat['accounts']:
        weibo_mod.fetch_comments(
            by_uid[acc['uid']], acc, WB_COOKIE, get=fake_get, sleep=naps.append,
            cache=cache, budget=budget, pause=0.5, now=NOW,
        )

    assert len(cmt_calls) == 6
    assert budget.used == 6 and not budget.available
    assert len(naps) == 6 and min(naps) >= 3.0
    fetched_ids = [u.split('id=')[1].split('&')[0] for u in cmt_calls]
    assert fetched_ids == ['11003', '11004', '22001', '22002', '33001', '33002']
    assert '11001' not in cache and '11002' not in cache and '11005' not in cache and '44001' not in cache
    # 空回包也记 fetched_at，6h 内不重抓
    assert cache['11004'] == {'fetched_at': int(NOW.timestamp()), 'comments': []}

    # map_posts 挂载热评且不原地污染缓存
    mapped = weibo_mod.map_posts(by_uid['100001'], plat, plat['accounts'][0], NOW.isoformat(), comments=cache)
    by_mid = {it['url'].rsplit('/', 1)[1]: it for it in mapped}
    assert len(by_mid['A3']['blogger']['comments']) == 10
    assert 'comments' not in by_mid['A4']['blogger']
    by_mid['A3']['blogger']['comments'][0]['text_zh'] = '不应污染缓存'
    assert 'text_zh' not in cache['11003']['comments'][0]

    # 缓存容量裁剪：保留最近 400 帖（按 fetched_at）
    big_cache = {
        str(800000 + i): {'fetched_at': 1700000000 + i, 'comments': []}
        for i in range(450)
    }
    cpath = tmp_path / 'comments-cache.json'
    weibo_mod.save_comments_cache(cpath, big_cache)
    reloaded = weibo_mod.load_comments_cache(cpath)
    assert len(reloaded) == 400
    assert '800000' not in reloaded and '800049' not in reloaded
    assert '800050' in reloaded and '800449' in reloaded


# ---------- 4. 逐条评论翻译闸门与零英文外露 ----------

def test_per_comment_tristate_translation_backfill_and_zero_english_leak(tmp_path, monkeypatch):
    """红队边界 5：中英混杂评论逐条送译与逐条回填（1 条未译绝不拖垮同帖已译评论），未译英文评论仅剔除不阻塞主帖，静态 JSON/RSS/搜索零英文外露。"""
    # 脱敏真实样本第 16 条英文评论触发 translate
    assert text_gate_state('Are you CiCi？[doge]', strict=True) == 'translate'
    assert text_gate_state('请问怎么判断这是AI[求饶]', strict=True) == 'chinese'
    assert text_gate_state('👍', strict=True) == 'no_translate'

    en_cached = 'Are you CiCi？[doge]'
    en_pending = 'SECRET_UNTRANSLATED_COMMENT We should review the previous draft before shipping.'
    mixed_pending = '前排围观测试，顺便说一句。Please review the previous draft carefully.'
    long_en = ('This benchmark comparison shows strong latency improvements across models. ' * 400).strip()
    assert len(long_en) > BODY_CHARS

    # 混合中英触发 mul 避免被 zh 守卫跳过
    m_txt, m_lang = comment_translation_input({'handle': '1', 'text': mixed_pending})
    assert m_txt == mixed_pending and m_lang == 'mul'
    # 超长英文按 BODY_CHARS 截断
    l_txt, l_lang = comment_translation_input({'handle': '2', 'text': long_en})
    assert l_txt == clip(long_en, BODY_CHARS) and l_lang == 'en'

    cache_path = tmp_path / 'translate' / 'cache.json'
    cache = Cache(cache_path)
    cache.put(en_cached, 'en', '你是 CiCi 吗？[doge]', 'synthetic')
    cache.save()

    item = {
        'id': 'weibo-1560906700:cmt-mix', 'kind': 'post', 'channel': None,
        'source_id': 'weibo-1560906700', 'source_name': '测试博主',
        'title': '', 'summary': '这是一条中文微博主帖，带中英混杂热评。', 'body': '这是一条中文微博主帖，带中英混杂热评。',
        'url': 'https://weibo.com/1560906700/CmtMix', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1560906700', 'display_name': '测试博主', 'media': [], 'quote': None,
            'metrics': {'reply': 67, 'repost': 5, 'like': 120},
            'comments': [
                {'handle': '9000000001', 'display_name': '中文评', 'text': '女鬼直播，在线刷纸火箭', 'like': 147},
                {'handle': '9000000020', 'display_name': '已译英文评', 'text': en_cached, 'like': 80},
                {'handle': '9000000025', 'display_name': '未译英文评', 'text': en_pending, 'like': 50},
                {'handle': '9000000026', 'display_name': '未译混排评', 'text': mixed_pending, 'like': 30},
                {'handle': '9000000027', 'display_name': '纯表情评', 'text': '👍', 'like': 10},
                {'handle': '9000000028', 'display_name': '超长英文评', 'text': long_en, 'like': 5},
            ],
        },
    }

    # 1) translate_comments 逐条翻译：en_cached 立刻拿到 text_zh，不因 en_pending / mixed_pending 未译而失败！
    tr = Translator('cache', Cache(cache_path))
    translate_comments(item, tr)
    tr.save()
    by_who = {c['display_name']: c for c in item['blogger']['comments']}
    assert by_who['已译英文评']['text_zh'] == '你是 CiCi 吗？[doge]'
    assert 'text_zh' not in by_who['未译英文评']
    assert 'text_zh' not in by_who['未译混排评']
    assert 'text_zh' not in by_who['中文评']
    assert 'text_zh' not in by_who['纯表情评']
    pending_srcs = {v['src'] for v in tr.cache.pending.values()}
    assert en_pending in pending_srcs and mixed_pending in pending_srcs and clip(long_en, BODY_CHARS) in pending_srcs
    assert '👍' not in pending_srcs and '女鬼直播，在线刷纸火箭' not in pending_srcs

    # 2) 全站构建（静态 JSON + RSS + search-index）：主帖照常上架，未译英文/混排评论被精准剔除，零英文外露！
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': [item],
    }, ensure_ascii=False), encoding='utf-8')
    site_dir = tmp_path / 'site'
    site_builder.build(
        site_dir, in_dir, now=NOW, public_base='https://news.example.test',
        hot_archive_dir=tmp_path / 'hot', brief_archive_dir=tmp_path / 'brief',
    )
    archive_build([item], site_dir, archive_dir=tmp_path / 'arch', generated_at=NOW)

    all_public = ''.join(p.read_text(encoding='utf-8') for p in (site_dir / 'data').rglob('*.json')) + (site_dir / 'rss.xml').read_text(encoding='utf-8')
    assert 'SECRET_UNTRANSLATED_COMMENT' not in all_public
    assert 'Please review the previous draft' not in all_public
    assert 'strong latency improvements' not in all_public
    assert 'Are you CiCi' not in all_public

    assert json.loads((site_dir / 'data' / 'bloggers.json').read_text(encoding='utf-8'))['items'] == []
    pub_bl = json.loads((site_dir / 'data' / 'blogger' / 'weibo' / 'all' / 'page-1.json').read_text(encoding='utf-8'))['items'][0]
    pub_cmts = pub_bl['blogger']['comments']
    assert [c['display_name'] for c in pub_cmts] == ['中文评', '已译英文评', '纯表情评']
    assert pub_cmts[1]['text'] == '你是 CiCi 吗？[doge]' and pub_cmts[1]['text_zh'] == '你是 CiCi 吗？[doge]'
    assert pub_cmts[2]['text'] == '👍'

    # 3) _backfill_cached_translation 只读逐条回填（新补入 mixed_pending + long_en，en_pending 仍缺）
    c2 = Cache(cache_path)
    c2.put(mixed_pending, 'mul', '前排围观测试，顺便说一句。请仔细复核上一版草稿。', 'synthetic')
    c2.put(clip(long_en, BODY_CHARS), 'en', '这份基准对比展示了跨模型的显著延迟优化。', 'synthetic')
    c2.save()

    ro_cache = Cache(cache_path)
    monkeypatch.setattr(ro_cache, 'want', lambda *a, **k: pytest.fail('回填不得追加 pending'))
    monkeypatch.setattr(ro_cache, 'save', lambda *a, **k: pytest.fail('回填不得写盘'))
    backfilled = runmod._backfill_cached_translation(item, ro_cache)
    bf_by_who = {c['display_name']: c for c in backfilled['blogger']['comments']}
    assert bf_by_who['未译混排评']['text_zh'] == '前排围观测试，顺便说一句。请仔细复核上一版草稿。'
    assert bf_by_who['超长英文评']['text_zh'] == '这份基准对比展示了跨模型的显著延迟优化。'
    assert 'text_zh' not in bf_by_who['未译英文评']
    assert 'text_zh' not in by_who['未译混排评']  # 不原地篡改旧快照

    pub_after = site_item(backfilled)
    assert [c['display_name'] for c in pub_after['blogger']['comments']] == ['中文评', '已译英文评', '未译混排评', '纯表情评', '超长英文评']


# ---------- 5. 纯表情短评转发（1B-1 公网复核尾巴） ----------

def test_emoji_short_comment_repost_keeps_emoji_summary_and_never_duplicates_quote():
    """红队边界 6：纯表情短评转发（如 body="🐎"）在 site_item 输出保持 summary="🐎"、绝不拿 quote.text 覆盖 summary；英文未译原帖时也照常保留表情与翻译中占位。"""
    quote_body = '这是一条很长的中文原帖正文，绝不应该被塞进列表卡的 summary 导致重复渲染。'
    item_zh = {
        'id': 'weibo-1560906700:emoji-repost', 'kind': 'post', 'channel': None,
        'source_id': 'weibo-1560906700', 'source_name': '测试博主',
        'title': '', 'summary': '🐎', 'body': '🐎',
        'url': 'https://weibo.com/1560906700/EmojiRepost', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1560906700', 'display_name': '测试博主', 'media': [],
            'quote': {
                'handle': '1708877153', 'display_name': '原帖作者',
                'text': quote_body, 'url': 'https://weibo.com/1708877153/Orig1',
            },
        },
    }
    pub = site_item(item_zh)
    assert pub is not None
    assert pub['title'] == ''
    assert pub['summary'] == '🐎'
    assert pub['body'] == '🐎'
    assert pub['blogger']['quote']['text'] == quote_body

    # 英文原帖未译完 + 博主纯表情短评 "🐎"：保留 "🐎" + 原帖翻译中占位，零英文外露
    item_en_q = {
        **item_zh,
        'id': 'weibo-1560906700:emoji-repost-en',
        'blogger': {
            **item_zh['blogger'],
            'quote': {
                'handle': '1708877153', 'display_name': '原帖作者',
                'text': 'SECRET_ENGLISH_QUOTE We released a major update today.',
                'url': 'https://weibo.com/1708877153/OrigEn',
            },
        },
    }
    pub_en = site_item(item_en_q)
    assert pub_en is not None
    assert pub_en['summary'] == '🐎'
    assert pub_en['body'] == '🐎'
    assert pub_en['blogger']['quote']['translation_pending'] is True
    assert pub_en['blogger']['quote']['text'] == ''
    assert 'SECRET_ENGLISH_QUOTE' not in json.dumps(pub_en, ensure_ascii=False)


# ---------- 6. 同源防泄露通道 + 坏可选字段清洗 ----------

def test_comments_same_origin_redirect_blocked_and_bad_comment_urls_stripped():
    """红队边界 7：buildComments 遇跨域重定向被 SameOriginRedirect 拦下并隔离为热评冷却；评论中危险 avatar/url 在出版边界被剥离而不作废该评论。"""
    class RedirectOpener:
        def open(self, req, timeout=0):
            raise weibo_mod.RedirectBlocked('https://evil.example/steal')

    def opener_get(url, cookie):
        return weibo_mod.http_json(url, cookie, opener=RedirectOpener())

    p1 = _weibo_post('5373596746648722', 'Post1', comments_count=10)
    cache = {}
    budget = weibo_mod.CommentsBudget()
    weibo_mod.fetch_comments([p1], {'handle': '1560906700', 'uid': '1560906700'}, WB_COOKIE,
                             get=opener_get, sleep=lambda _: None, cache=cache, budget=budget, now=NOW)
    assert budget.aborted is True
    assert cache['5373596746648722'] == {'fetched_at': int(NOW.timestamp()), 'comments': []}

    # 坏 avatar / url 被 _public_discussion 剥离，中文正文照常通过
    item = {
        'id': 'weibo-1:badcmt', 'kind': 'post', 'channel': None,
        'source_id': 'weibo-1', 'source_name': '微博',
        'title': '', 'summary': '主帖正文', 'body': '主帖正文',
        'url': 'https://weibo.com/1/badcmt', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1', 'display_name': '博主', 'media': [], 'quote': None,
            'comments': [{
                'handle': '90001', 'display_name': '热心网友', 'text': '这是一条正常中文评论。', 'like': 12,
                'avatar': 'javascript:alert(1)', 'url': 'javascript:void(0)',
            }],
        },
    }
    pub = site_item(item)
    assert pub is not None
    c = pub['blogger']['comments'][0]
    assert c['text'] == '这是一条正常中文评论。'
    assert 'avatar' not in c and 'url' not in c
