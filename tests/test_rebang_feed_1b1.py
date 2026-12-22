"""PR 1B-1 微博转发原帖补齐 + 媒体本地化 + 三态翻译闸门闭环单元测试与红队边界回归测试。"""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image

from rebang.bloggers import media as media_mod
from rebang.bloggers import run as runmod
from rebang.bloggers import weibo as weibo_mod
from rebang.bloggers.common import BODY_CHARS, clip, quote_translation_input, translate_quote
from rebang.bloggers.jike import jike_posts
from rebang.chinese_news import site_item, text_gate_state
from rebang.contract.schema import load_bloggers, validate_item
from rebang.site import builder as site_builder
from rebang.translate import Cache, Translator, pending_rank

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=BEIJING)
FX_BL = Path(__file__).parent / 'fixtures' / 'rebang' / 'bloggers'
WB_COOKIE = 'SUB=FAKE-1B1-COOKIE; SUBP=FAKE'


def _png_bytes(color=(60, 120, 180), size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return buf.getvalue()


def _weibo_platform(handles=('1560906700', '2169039837')):
    return {
        'id': 'weibo',
        'name': '微博',
        'login': True,
        'accounts': [{'handle': h, 'uid': h, 'name': f'博主{h}'} for h in handles],
    }


def _rt_post(mid='OrigMid1', *, text='原帖截断正文', is_long=True, avatar='https://tvax3.sinaimg.cn/av.jpg?Expires=123',
             pics=None, video_url=None, deleted=False):
    if deleted:
        return {'idstr': '999', 'mblogid': mid, 'text_raw': '抱歉，此微博已被作者删除。', 'user': {}}
    rt = {
        'idstr': '9001' + mid,
        'mblogid': mid,
        'created_at': 'Mon Dec 07 10:00:00 +0800 2026',
        'text_raw': text,
        'isLongText': is_long,
        'user': {
            'idstr': '7001',
            'screen_name': '原帖作者',
            'avatar_hd': avatar,
            'verified': True,
        },
    }
    if pics:
        rt['pic_ids'] = [f'p{i}' for i in range(len(pics))]
        rt['pic_infos'] = {
            f'p{i}': {'largest': {'url': url, 'width': 800, 'height': 600}, 'type': 'pic'}
            for i, url in enumerate(pics)
        }
    if video_url:
        rt['page_info'] = {
            'object_type': 'video',
            'page_pic': 'https://wx3.sinaimg.cn/orj480/vcover.jpg',
            'media_info': {'duration': 12, 'mp4_720p_mp4': video_url},
        }
    return rt


def _outer_post(mid='Outer1', *, text='博主评论', is_long=False, rt=None, pics=None, video_url=None,
                created_at='Mon Dec 07 12:00:00 +0800 2026'):
    w = {
        'idstr': '5001' + mid,
        'mblogid': mid,
        'created_at': created_at,
        'text_raw': text,
        'isLongText': is_long,
        'user': {
            'idstr': '1560906700',
            'screen_name': '测试博主',
            'avatar_hd': 'https://tva1.sinaimg.cn/outer-av.jpg?ssig=abc',
            'verified': True,
        },
        'attitudes_count': 12,
        'comments_count': 3,
        'reposts_count': 4,
    }
    if rt is not None:
        w['retweeted_status'] = rt
    if pics:
        w['pic_ids'] = [f'op{i}' for i in range(len(pics))]
        w['pic_infos'] = {
            f'op{i}': {'largest': {'url': url, 'width': 640, 'height': 480}, 'type': 'pic'}
            for i, url in enumerate(pics)
        }
    if video_url:
        w['page_info'] = {
            'object_type': 'video',
            'page_pic': 'https://wx3.sinaimg.cn/orj480/vcover.jpg',
            'media_info': {'duration': 12, 'mp4_720p_mp4': video_url},
        }
    return w


# ---------- 1. 错误隔离与风控预算 ----------

@pytest.mark.parametrize('failure_mode', ['ok_not_1', 'http_403_login_expired', 'non_json', 'rate_limit_429', 'network'])
def test_quote_longtext_error_never_triggers_login_expired_and_sets_cooldown(tmp_path, failure_mode):
    """红队边界 1：原帖 longtext 遇 ok≠1 / 403 / 非JSON / 429 / 网络异常，绝不判 login_expired、不丢主帖、不中断后续账号，并记失败冷却。"""
    p1 = _outer_post('M1', rt=_rt_post('RT_FAIL_1', text='原帖截断一', is_long=True))
    p2 = _outer_post('M2', rt=_rt_post('RT_SKIP_2', text='原帖截断二', is_long=True),
                     created_at='Mon Dec 07 11:00:00 +0800 2026')
    p3 = _outer_post('M3', rt=_rt_post('RT_SKIP_3', text='第二账号原帖', is_long=True))
    calls = []

    def fake_get(url, cookie):
        calls.append(url)
        if '/mymblog?' in url:
            if 'uid=1560906700' in url:
                return {'ok': 1, 'data': {'list': [p1, p2]}}
            return {'ok': 1, 'data': {'list': [p3]}}
        if '/longtext?id=RT_FAIL_1' in url:
            if failure_mode == 'ok_not_1':
                return {'ok': 0, 'msg': 'blocked'}
            if failure_mode == 'http_403_login_expired':
                raise weibo_mod.WeiboError('login_expired')
            if failure_mode == 'non_json':
                return '<html>login</html>'
            if failure_mode == 'rate_limit_429':
                raise weibo_mod.WeiboError('http_429')
            raise weibo_mod.WeiboError('network')
        raise AssertionError(f'中止本轮原帖长文补抓后不应再请求 {url}')

    plat = _weibo_platform(('1560906700', '2169039837'))
    cache = {}
    budget = weibo_mod.QuoteLongtextBudget()
    slept = []
    posts1, cache = weibo_mod.fetch_account(
        plat['accounts'][0], WB_COOKIE, get=fake_get, sleep=slept.append, cache=cache,
        pause=0, quote_budget=budget, now=NOW,
    )
    posts2, cache = weibo_mod.fetch_account(
        plat['accounts'][1], WB_COOKIE, get=fake_get, sleep=slept.append, cache=cache,
        pause=0, quote_budget=budget, now=NOW,
    )
    assert len(posts1) == 2 and len(posts2) == 1
    assert budget.aborted is True
    assert sum('/longtext?' in u for u in calls) == 1
    assert isinstance(cache['RT_FAIL_1'], dict) and cache['RT_FAIL_1']['failed_at'] == int(NOW.timestamp())
    assert slept and min(slept) >= 3.0

    # 主帖 100% 照常入库，回退用原帖 text_raw
    items1 = weibo_mod.map_posts(posts1, plat, plat['accounts'][0], NOW.isoformat(), cache)
    assert len(items1) == 2
    assert items1[0]['blogger']['quote']['text'] == '原帖截断一'
    assert all(validate_item(it) == [] for it in items1)

    # 30 分钟后重跑：命中失败冷却，不重复请求 RT_FAIL_1
    calls_30m = []

    def get_30m(url, cookie):
        calls_30m.append(url)
        if '/mymblog?' in url:
            return {'ok': 1, 'data': {'list': [p1]}}
        raise AssertionError(f'30 分钟冷却期内不应重试 {url}')

    weibo_mod.fetch_account(
        plat['accounts'][0], WB_COOKIE, get=get_30m, sleep=lambda _: None, cache=cache,
        quote_budget=weibo_mod.QuoteLongtextBudget(), now=NOW + timedelta(minutes=30),
    )
    assert sum('/longtext?' in u for u in calls_30m) == 0

    # 7 小时后（超过 6h TTL）：允许再次尝试并成功覆盖冷却记录
    calls_7h = []

    def get_7h(url, cookie):
        calls_7h.append(url)
        if '/mymblog?' in url:
            return {'ok': 1, 'data': {'list': [p1]}}
        if '/longtext?id=RT_FAIL_1' in url:
            return {'ok': 1, 'data': {'longTextContent': '冷却过期后补全的完整原帖正文。'}}
        raise AssertionError(url)

    weibo_mod.fetch_account(
        plat['accounts'][0], WB_COOKIE, get=get_7h, sleep=lambda _: None, cache=cache,
        quote_budget=weibo_mod.QuoteLongtextBudget(), now=NOW + timedelta(hours=7),
    )
    assert sum('/longtext?' in u for u in calls_7h) == 1
    assert cache['RT_FAIL_1'] == '冷却过期后补全的完整原帖正文。'


def test_quote_longtext_global_cap_10_and_pause_floor():
    """红队边界 2：单轮跨账号原帖 longtext 补抓全局硬上限 ≤10 次且每次间隔 ≥3.0s。"""
    plat = _weibo_platform(('1560906700', '2169039837'))
    acc1_posts = [
        _outer_post(f'A1_{i}', rt=_rt_post(f'RT1_{i}', is_long=True),
                    created_at=f'Mon Dec 07 {10 + i:02d}:00:00 +0800 2026')
        for i in range(7)
    ]
    acc2_posts = [
        _outer_post(f'A2_{i}', rt=_rt_post(f'RT2_{i}', is_long=True),
                    created_at=f'Mon Dec 07 {10 + i:02d}:00:00 +0800 2026')
        for i in range(7)
    ]
    lt_calls, naps = [], []

    def fake_get(url, cookie):
        if 'uid=1560906700' in url:
            return {'ok': 1, 'data': {'list': acc1_posts}}
        if 'uid=2169039837' in url:
            return {'ok': 1, 'data': {'list': acc2_posts}}
        if '/longtext?id=' in url:
            mid = url.rsplit('=', 1)[1]
            lt_calls.append(mid)
            return {'ok': 1, 'data': {'longTextContent': f'完整长文 {mid}'}}
        raise AssertionError(url)

    budget = weibo_mod.QuoteLongtextBudget()
    cache = {}
    weibo_mod.fetch_account(plat['accounts'][0], WB_COOKIE, get=fake_get, sleep=naps.append, cache=cache,
                            limit=10, pause=0.5, quote_budget=budget, now=NOW)
    weibo_mod.fetch_account(plat['accounts'][1], WB_COOKIE, get=fake_get, sleep=naps.append, cache=cache,
                            limit=10, pause=0.5, quote_budget=budget, now=NOW)
    assert len(lt_calls) == 10
    assert budget.used == 10 and not budget.available
    assert len(naps) == 10 and min(naps) >= 3.0


# ---------- 2. 媒体去重、纯转发识别、无正文原帖兜底与回滚兼容 ----------

def test_media_dedup_pure_forward_and_no_text_rt_fallback():
    """红队边界 3：镜像视频去协议与 query 比对去重、绝不动博主自配 pic_infos、纯转发仅设 kind='forward'、无正文原帖媒体留外层。"""
    plat = _weibo_platform(('1560906700',))
    acc = plat['accounts'][0]
    posts = [
        # 1) 带评转发 + 外层自配图 + 外层镜像视频（协议与 query 与原帖不同）
        _outer_post(
            'CommentWithOwnPic',
            text='博主自己的评论配图',
            pics=['https://wx1.sinaimg.cn/large/own-pic.jpg'],
            video_url='http://f.video.weibocdn.com/o0/same.mp4?label=sd&Expires=1',
            rt=_rt_post('RT_VID', text='原帖带视频', is_long=False,
                        video_url='https://f.video.weibocdn.com/o0/same.mp4?label=hd&Expires=9'),
            created_at='Mon Dec 07 14:00:00 +0800 2026',
        ),
        # 2) 纯转发（"转发微博" 默认占位）
        _outer_post(
            'PureFwd',
            text='转发微博',
            rt=_rt_post('RT_PICS', text='纯转发原帖正文', is_long=False,
                        pics=['https://wx2.sinaimg.cn/large/rt1.jpg', 'https://wx2.sinaimg.cn/large/rt2.jpg']),
            created_at='Mon Dec 07 13:00:00 +0800 2026',
        ),
        # 3) 原帖无正文（仅图片）：item:762 起保留纯媒体引用框，原帖图片归位 quote.media
        _outer_post(
            'NoTextRT',
            text='看图',
            rt=_rt_post('RT_NOTEXT', text='', is_long=False, pics=['https://wx3.sinaimg.cn/large/onlypic.jpg']),
            created_at='Mon Dec 07 12:00:00 +0800 2026',
        ),
        # 4) 原帖缺作者信息但带图：无法建引用框，媒体兜底留外层
        _outer_post(
            'AuthorlessRT',
            text='原帖作者不可见',
            rt={'idstr': '9001NOAUTH', 'mblogid': 'RT_NOAUTH', 'created_at': 'Mon Dec 07 10:00:00 +0800 2026',
                'text_raw': '', 'user': {}, 'pic_ids': ['p0'],
                'pic_infos': {'p0': {'largest': {'url': 'https://wx3.sinaimg.cn/large/noauth.jpg', 'width': 640, 'height': 480}, 'type': 'pic'}}},
            created_at='Mon Dec 07 11:00:00 +0800 2026',
        ),
    ]
    items = weibo_mod.map_posts(posts, plat, acc, NOW.isoformat())
    assert len(items) == 4 and all(validate_item(it) == [] for it in items)
    by = {it['url'].rsplit('/', 1)[1]: it for it in items}

    # 1) 镜像视频已删，博主自配 pic_infos 100% 保留，原帖视频在 quote.media
    c = by['CommentWithOwnPic']
    assert [m['url'] for m in c['blogger']['media']] == ['https://wx1.sinaimg.cn/large/own-pic.jpg']
    assert c['blogger']['quote']['media'][0]['type'] == 'video'
    assert 'kind' not in c['blogger']['quote']
    assert 'verified' not in c['blogger']['quote']

    # 2) 纯转发：kind='forward'，外层 summary/body 清空，image 兜底指向原帖首图
    f = by['PureFwd']
    assert f['body'] == '' and f['summary'] == ''
    assert f['blogger']['quote']['kind'] == 'forward'
    assert len(f['blogger']['quote']['media']) == 2
    assert f['image']['url'] == 'https://wx2.sinaimg.cn/large/rt1.jpg'

    # 3) 无正文纯图原帖：保留 quote（text='' + media），不把原帖图片误塞到外层
    n = by['NoTextRT']
    assert n['blogger']['media'] == []
    assert n['blogger']['quote']['text'] == ''
    assert [m['url'] for m in n['blogger']['quote']['media']] == ['https://wx3.sinaimg.cn/large/onlypic.jpg']
    assert n['image']['url'] == 'https://wx3.sinaimg.cn/large/onlypic.jpg'

    # 4) 缺作者原帖无法建引用框：媒体仍兜底留外层
    a = by['AuthorlessRT']
    assert a['blogger']['quote'] is None
    assert [m['url'] for m in a['blogger']['media']] == ['https://wx3.sinaimg.cn/large/noauth.jpg']


def test_rollback_schema_compatibility_and_bad_optional_fields(tmp_path):
    """红队边界 4：longtext-cache 向后兼容旧版字符串加载器；坏可选字段只丢该字段不作废整条或整份快照；即刻与历史旧卡零回归。"""
    # 1) cache 含冷却对象，旧版只认 str 的加载逻辑不会崩溃
    cache_path = tmp_path / 'longtext-cache.json'
    weibo_mod.save_cache(cache_path, {'GoodMid': '完整长文', 'BadMid': {'failed_at': int(NOW.timestamp())}})
    raw = json.loads(cache_path.read_text(encoding='utf-8'))
    old_loader = {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}
    assert old_loader == {'GoodMid': '完整长文'}
    new_loader = weibo_mod.load_cache(cache_path)
    assert new_loader['GoodMid'] == '完整长文' and new_loader['BadMid']['failed_at'] == int(NOW.timestamp())

    # 2) 坏的可选字段（非法 avatar/url/media/avatar_local + 未译 alt）只丢该字段，整条照常通过
    item = {
        'id': 'weibo-1:badopt', 'kind': 'post', 'channel': None, 'source_id': 'weibo-1', 'source_name': '微博',
        'title': '', 'summary': '评论一下', 'body': '评论一下', 'url': 'https://weibo.com/1/badopt',
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1', 'display_name': '博主', 'media': [],
            'quote': {
                'handle': '2', 'display_name': '原博主', 'text': '这是一条中文原帖。',
                'avatar': 'javascript:alert(1)',
                'avatar_local': {'path': '', 'rel': '../escape.webp'},
                'url': 'javascript:void(0)',
                'media': [
                    'not-a-dict',
                    {'type': 'unknown', 'url': 'https://img.test/x.jpg'},
                    {'type': 'image', 'url': 'javascript:alert(2)'},
                    {'type': 'image', 'url': 'https://img.test/good.jpg', 'alt': 'Untranslated English alt'},
                ],
            },
        },
    }
    assert validate_item(item) == []
    pub = site_item(item)
    assert pub is not None
    q = pub['blogger']['quote']
    assert 'avatar' not in q and 'avatar_local' not in q and 'url' not in q
    assert q['media'] == [{'type': 'image', 'url': 'https://img.test/good.jpg'}]

    # 3) 即刻旧卡与存量旧卡回归
    jike_plat = next(p for p in load_bloggers()['platforms'] if p['id'] == 'jike')
    jike_acc = next(a for a in jike_plat['accounts'] if a['handle'] == 'C0052298-F57E-483F-9BBA-0C6BF17AB59E')
    j_items = jike_posts((FX_BL / 'rss_jike_rsshub.xml').read_bytes(), jike_plat, jike_acc, NOW.isoformat())
    repost = next(i for i in j_items if i['blogger']['quote'])
    j_pub = site_item(repost)
    assert j_pub is not None and j_pub['blogger']['quote']['text'] == repost['blogger']['quote']['text']


# ---------- 3. 媒体本地化、prune 与建站复制 ----------

def test_localize_weibo_prune_and_builder_cover_quote_avatar_and_media(tmp_path):
    """红队边界 5：localize_weibo / prune / _localize_blogger_media 同步覆盖 quote.avatar_local 与 quote.media[*]，并兜底首图与剥离未本地化 sinaimg 头像。"""
    png = _png_bytes()
    fetched = []

    def fake_get(url):
        fetched.append(url)
        if 'fail-av' in url:
            raise RuntimeError('403')
        return png

    item = {
        'id': 'weibo-1:loc1', 'kind': 'post', 'channel': None, 'source_id': 'weibo-1', 'source_name': '微博',
        'title': '', 'summary': '', 'body': '', 'url': 'https://weibo.com/1/loc1', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1', 'display_name': '博主',
            'avatar': 'https://tva1.sinaimg.cn/outer-av.jpg',
            'media': [],
            'quote': {
                'kind': 'forward', 'handle': '2', 'display_name': '原博主', 'text': '纯转发带图与视频。',
                'avatar': 'https://tvax3.sinaimg.cn/quote-av.jpg',
                'media': [
                    {'type': 'image', 'url': 'https://wx1.sinaimg.cn/large/q1.jpg'},
                    {'type': 'video', 'url': 'https://f.video.weibocdn.com/o0/v.mp4',
                     'preview_url': 'https://wx2.sinaimg.cn/orj480/qv.jpg'},
                ],
            },
        },
    }
    item_fail_av = {
        'id': 'weibo-1:loc2', 'kind': 'post', 'channel': None, 'source_id': 'weibo-1', 'source_name': '微博',
        'title': '', 'summary': '带评', 'body': '带评', 'url': 'https://weibo.com/1/loc2', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1', 'display_name': '博主', 'media': [],
            'quote': {
                'handle': '3', 'display_name': '缺头像原博主', 'text': '头像下载失败的中文原帖。',
                'avatar': 'https://tvax3.sinaimg.cn/fail-av.jpg',
            },
        },
    }
    mdir = tmp_path / 'media'
    stats = media_mod.localize_weibo([item, item_fail_av], mdir, get=fake_get)
    assert stats['saved'] == 4 and stats['failed'] == 1
    assert 'https://f.video.weibocdn.com/o0/v.mp4' not in fetched
    assert item['blogger']['quote']['avatar_local']['rel'].startswith('weibo/')
    assert item['blogger']['quote']['media'][0]['local']['rel'].startswith('weibo/')
    assert item['blogger']['quote']['media'][1]['preview_local']['rel'].startswith('weibo/')
    assert item['image_local'] == item['blogger']['quote']['media'][0]['local']
    assert 'avatar_local' not in item_fail_av['blogger']['quote']

    # prune 保留 quote.avatar_local 与 quote.media[*]
    assert media_mod.prune([item, item_fail_av], mdir, platform='weibo') == 0

    # 站点构建：复制到 site/media/weibo/，且未本地化的 sinaimg quote 头像被剥离防 403
    pub1 = site_item(item)
    pub2 = site_item(item_fail_av)
    assert pub1 is not None and pub2 is not None
    site_dir = tmp_path / 'site'
    site_dir.mkdir()
    copied = site_builder.localize_images([pub1, pub2], site_dir)
    assert copied == 4
    q1 = pub1['blogger']['quote']
    assert q1['avatar'].startswith('media/weibo/') and (site_dir / q1['avatar']).is_file()
    assert q1['media'][0]['url'].startswith('media/weibo/') and (site_dir / q1['media'][0]['url']).is_file()
    assert q1['media'][1]['preview_url'].startswith('media/weibo/') and q1['media'][1]['url'].startswith('https://f.video')
    assert pub1['image']['url'].startswith('media/weibo/')
    assert 'avatar' not in pub2['blogger']['quote']

    # 帖子消失后 prune 清理全部 4 个文件
    assert media_mod.prune([], mdir, platform='weibo') == 4


# ---------- 4. 三态翻译闸门、translate_quote、回填与阿欢裁定 ----------

def test_tristate_gate_pure_forward_emoji_thumb_and_passthrough(tmp_path):
    """红队边界 6：纯转发 + 👍 + 缩略图、纯数字、纯链接原样放行且不进待译队列，不输出全空卡片。"""
    for txt in ('👍', '2026-12-08', 'https://example.com/a', '🔥 100% https://example.com/b'):
        assert text_gate_state(txt, strict=True) == 'no_translate'
    assert text_gate_state('这是一条中文原帖，含 Claude Code 2.0。', strict=True) == 'chinese'
    assert text_gate_state('We just shipped a new release today.', strict=True) == 'translate'

    cache = Cache(tmp_path / 'cache.json')
    tr = Translator('cache', cache)
    item = {
        'id': 'weibo-1:emoji-fwd', 'kind': 'post', 'channel': None, 'source_id': 'weibo-1', 'source_name': '微博',
        'title': '', 'summary': '', 'body': '', 'url': 'https://weibo.com/1/emoji',
        'image': {'url': 'https://wx1.sinaimg.cn/thumb.jpg'},
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1', 'display_name': '博主', 'media': [],
            'quote': {
                'kind': 'forward', 'handle': '2', 'display_name': '原博主', 'text': '👍',
                'url': 'https://weibo.com/2/orig-emoji',
                'media': [{'type': 'image', 'url': 'https://wx1.sinaimg.cn/thumb.jpg'}],
            },
        },
    }
    translate_quote(item, tr)
    assert cache.pending == {}
    pub = site_item(item)
    assert pub is not None
    assert pub['blogger']['quote']['kind'] == 'forward'
    assert pub['blogger']['quote']['text'] == '👍'
    assert len(pub['blogger']['quote']['media']) == 1


def test_translate_quote_priority_backfill_and_pure_forward_english_lifecycle(tmp_path, monkeypatch):
    """红队边界 7：quote 待译优先级高于 comment；英文纯转发未译完整条拦截；留存旧卡只读回填 quote.text_zh（同 src_lang 与 BODY_CHARS 截断）；译完代入标题前放行。"""
    assert pending_rank('k1', {'src': 'hello', 'kind': 'quote'}) < pending_rank('k2', {'src': 'hello', 'kind': 'comment'})
    assert pending_rank('k0', {'src': 'hello', 'kind': 'summary'}) < pending_rank('k1', {'src': 'hello', 'kind': 'quote'})

    # 构造超长英文原帖（超过 BODY_CHARS）验证送译与回填严格共用同一截断文本与 src_lang
    long_en = ('Open source inference engine release notes. ' * 600).strip()
    assert len(long_en) > BODY_CHARS
    item = {
        'id': 'weibo-1:en-fwd', 'kind': 'post', 'channel': None, 'source_id': 'weibo-1', 'source_name': '微博',
        'title': '', 'summary': '', 'body': '', 'url': 'https://weibo.com/1/en-fwd', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1', 'display_name': '博主', 'media': [],
            'quote': {
                'kind': 'forward', 'handle': '2', 'display_name': 'OpenAI',
                'text': long_en,
                'url': 'https://weibo.com/2/en-orig',
            },
        },
    }
    # 未译完：纯转发整条返回 None（即使带图也拦截）
    item_with_img = {**item, 'image': {'url': 'https://img.test/p.jpg'}}
    assert site_item(item) is None
    assert site_item(item_with_img) is None

    # 送译入队：kind='quote'，src 已按 BODY_CHARS 截断
    cache_path = tmp_path / 'cache.json'
    cache = Cache(cache_path)
    tr = Translator('cache', cache)
    translate_quote(item, tr)
    cache.save()
    pending_rows = list(cache.pending.values())
    assert len(pending_rows) == 1
    assert pending_rows[0]['kind'] == 'quote'
    assert pending_rows[0]['src'] == clip(long_en, BODY_CHARS)
    assert pending_rows[0]['src_lang'] == 'en'

    # 写入译文缓存，验证 _backfill_cached_translation 只读回填且不发新请求
    zh_quote = '开源推理引擎正式发布更新说明，带来显著性能提升。'
    cache.put(clip(long_en, BODY_CHARS), 'en', zh_quote, 'synthetic')
    cache.save()

    ro_cache = Cache(cache_path)
    monkeypatch.setattr(ro_cache, 'want', lambda *a, **k: pytest.fail('回填不得追加 pending'))
    monkeypatch.setattr(ro_cache, 'save', lambda *a, **k: pytest.fail('回填不得写盘'))
    backfilled = runmod._backfill_cached_translation(item, ro_cache)
    assert backfilled['blogger']['quote']['text_zh'] == zh_quote
    assert 'text_zh' not in item['blogger']['quote']  # 不原地篡改旧快照

    # 译完后：无图英文纯转发因 quote.text_zh 在推导标题前代入，成功放行且 text == text_zh
    pub = site_item(backfilled)
    assert pub is not None
    assert pub['blogger']['quote']['text'] == zh_quote
    assert pub['blogger']['quote']['text_zh'] == zh_quote
    assert pub['blogger']['quote']['kind'] == 'forward'
    assert 'Open source inference' not in json.dumps(pub, ensure_ascii=False)


def test_commented_repost_untranslated_english_shows_pending_placeholder_zero_english_leak(tmp_path):
    """红队边界 8（阿欢裁定）：带评转发英文原帖未译完先发博主中文评论，引用位出 translation_pending 占位 + 原帖链接且公网零英文外露；译完自动补齐。"""
    en_secret = 'SECRET_UNTRANSLATED_QUOTE_SENTENCE We launched a brand new model benchmark today.'
    item = {
        'id': 'weibo-1:comment-en-q', 'kind': 'post', 'channel': None, 'source_id': 'weibo-1', 'source_name': '微博',
        'title': '', 'summary': '博主中文评论：这个基准测试很有参考价值。', 'body': '博主中文评论：这个基准测试很有参考价值。',
        'url': 'https://weibo.com/1/comment-en-q', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'zh',
        'blogger': {
            'platform': 'weibo', 'handle': '1', 'display_name': '科技博主', 'media': [],
            'quote': {
                'handle': '90001', 'display_name': '原帖作者',
                'text': en_secret,
                'url': 'https://weibo.com/90001/origEn',
                'published_at': NOW.isoformat(),
                'media': [{'type': 'image', 'url': 'https://img.test/q.png', 'alt': 'SECRET_ALT_TEXT'}],
            },
        },
    }

    # 1) 未译完：整站构建输出博主中文评论 + 原帖翻译中占位态 + 原帖链接，零未译英文外露
    in_dir = tmp_path / 'in1'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': [item],
    }, ensure_ascii=False), encoding='utf-8')
    out1 = tmp_path / 'site1'
    with mock.patch.object(site_builder, '_run_archive', lambda items, out_dir, report: None):
        site_builder.build(out1, in_dir, now=NOW, public_base='https://news.example.test',
                           hot_archive_dir=tmp_path / 'hot1', brief_archive_dir=tmp_path / 'brief1')

    dumped1 = ''.join(p.read_text(encoding='utf-8') for p in (out1 / 'data').rglob('*.json')) + (out1 / 'rss.xml').read_text(encoding='utf-8')
    assert 'SECRET_UNTRANSLATED_QUOTE_SENTENCE' not in dumped1
    assert 'SECRET_ALT_TEXT' not in dumped1
    assert 'brand new model benchmark' not in dumped1
    assert json.loads((out1 / 'data' / 'bloggers.json').read_text(encoding='utf-8'))['items'] == []
    bl1 = json.loads((out1 / 'data' / 'blogger' / 'weibo' / 'all' / 'page-1.json').read_text(encoding='utf-8'))['items'][0]
    assert bl1['body'] == '博主中文评论：这个基准测试很有参考价值。'
    q1 = bl1['blogger']['quote']
    assert q1['translation_pending'] is True
    assert q1['text'] == ''
    assert q1['url'] == 'https://weibo.com/90001/origEn'
    assert 'media' not in q1

    # 2) 译好补齐：自动展示中文原帖与原帖媒体（剥离未译 alt）
    item_done = json.loads(json.dumps(item))
    item_done['blogger']['quote']['text_zh'] = '我们今天发布了全新的模型基准测试。'
    in_dir2 = tmp_path / 'in2'
    in_dir2.mkdir()
    (in_dir2 / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': [item_done],
    }, ensure_ascii=False), encoding='utf-8')
    out2 = tmp_path / 'site2'
    with mock.patch.object(site_builder, '_run_archive', lambda items, out_dir, report: None):
        site_builder.build(out2, in_dir2, now=NOW, public_base='https://news.example.test',
                           hot_archive_dir=tmp_path / 'hot2', brief_archive_dir=tmp_path / 'brief2')

    dumped2 = ''.join(p.read_text(encoding='utf-8') for p in (out2 / 'data').rglob('*.json'))
    assert 'SECRET_UNTRANSLATED_QUOTE_SENTENCE' not in dumped2
    assert 'SECRET_ALT_TEXT' not in dumped2
    assert json.loads((out2 / 'data' / 'bloggers.json').read_text(encoding='utf-8'))['items'] == []
    bl2 = json.loads((out2 / 'data' / 'blogger' / 'weibo' / 'all' / 'page-1.json').read_text(encoding='utf-8'))['items'][0]
    q2 = bl2['blogger']['quote']
    assert 'translation_pending' not in q2
    assert q2['text'] == '我们今天发布了全新的模型基准测试。'
    assert q2['text_zh'] == '我们今天发布了全新的模型基准测试。'
    assert q2['media'] == [{'type': 'image', 'url': 'https://img.test/q.png'}]


def test_mixed_chinese_english_quote_uses_mul_consistently():
    """混合中英原帖（汉字较多但含未译英文整句）的 src_lang 统一用 mul，避免被 Translator 的 zh 守卫跳过导致死锁。"""
    q = {'handle': '2', 'text': '这是一段较长的中文背景说明，用于验证混合中英原帖不会因为汉字占比高而被误判跳过。Please review the previous draft.'}
    text, src_lang = quote_translation_input(q)
    assert text == q['text'] and src_lang == 'mul'
