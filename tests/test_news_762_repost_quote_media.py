"""item:762 红队边界与端到端回归测试：修复即刻 / 微博 / X 转发与引用内容丢图丢视频（纯后端合成样本，不联网）。"""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image

from rebang.bloggers import jike as jike_mod
from rebang.bloggers import media as media_mod
from rebang.bloggers import run as runmod
from rebang.bloggers import weibo as weibo_mod
from rebang.bloggers import x as x_mod
from rebang.bloggers.common import html_images, html_videos
from rebang.chinese_news import site_item
from rebang.contract.schema import ITEMS_SCHEMA, load_bloggers, validate_item, validate_items_envelope
from rebang.site import builder as site_builder

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=BEIJING)
X_NOW = datetime(2026, 12, 1, 3, 50, tzinfo=timezone.utc)
WB_CREATED = 'Thu Dec 17 20:00:00 +0800 2026'
X_HANDLES = [a['handle'] for p in load_bloggers()['platforms'] if p['id'] == 'x' for a in p['accounts']]
X_FIXTURE = Path(__file__).parent / 'fixtures' / 'rebang' / 'bloggers' / 'x_inbox_v1'
X_COVER = 'https://pbs.twimg.com/amplify_video_thumb/762/img/cover.jpg'
X_MP4 = 'https://video.twimg.com/amplify_video/762/vid/avc1/720x720/clip.mp4'


def _png_bytes(color=(40, 120, 200), size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return buf.getvalue()


def _platform(pid: str) -> dict:
    return next(p for p in load_bloggers()['platforms'] if p['id'] == pid)


def _jike_rss(*entries: tuple[str, str, str]) -> bytes:
    """Build synthetic RSSHub Jike RSS XML from (guid, title, html_description)."""
    rows = []
    for idx, (guid, title, desc) in enumerate(entries):
        rows.append(
            f'<item>'
            f'<title>{escape(title)}</title>'
            f'<description>{escape(desc)}</description>'
            f'<link>https://m.okjike.com/reposts/{guid}</link>'
            f'<guid isPermaLink="false">{guid}</guid>'
            f'<pubDate>Thu, 17 Dec 2026 {10 + idx:02d}:00:00 GMT</pubDate>'
            f'</item>'
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel>'
        '<title>合成即刻</title>'
        '<link>https://m.okjike.com/users/C0052298-F57E-483F-9BBA-0C6BF17AB59E</link>'
        '<image><url>https://cdnv2.ruguoapp.com/avatar.jpg</url></image>'
        + ''.join(rows)
        + '</channel></rss>'
    )
    return xml.encode('utf-8')


def _wb_post(mid='Wb762A', *, text='外层评价', rt=None, pics=None, page_info=None, url_struct=None):
    w = {
        'idstr': '5762' + str(abs(hash(mid)) % 100000),
        'mblogid': mid,
        'created_at': WB_CREATED,
        'text_raw': text,
        'user': {'idstr': '1560906700', 'screen_name': '合成博主', 'avatar_hd': 'https://tva1.sinaimg.cn/av.jpg?Expires=1'},
    }
    if rt is not None:
        w['retweeted_status'] = rt
    if pics:
        w['pic_ids'] = [f'p{i}' for i in range(len(pics))]
        w['pic_infos'] = {
            f'p{i}': {'largest': {'url': u, 'width': 800, 'height': 600}, 'type': 'pic'}
            for i, u in enumerate(pics)
        }
    if page_info is not None:
        w['page_info'] = page_info
    if url_struct is not None:
        w['url_struct'] = url_struct
    return w


def _wb_rt(mid='Rt762A', *, text='原帖内容', pics=None, page_info=None, url_struct=None):
    rt = {
        'idstr': '4762' + str(abs(hash(mid)) % 100000),
        'mblogid': mid,
        'created_at': WB_CREATED,
        'text_raw': text,
        'user': {'idstr': '7762', 'screen_name': '原帖博主', 'avatar_hd': 'https://tvax2.sinaimg.cn/rt-av.jpg?Expires=1'},
    }
    if pics:
        rt['pic_ids'] = [f'rp{i}' for i in range(len(pics))]
        rt['pic_infos'] = {
            f'rp{i}': {'largest': {'url': u, 'width': 900, 'height': 600}, 'type': 'pic'}
            for i, u in enumerate(pics)
        }
    if page_info is not None:
        rt['page_info'] = page_info
    if url_struct is not None:
        rt['url_struct'] = url_struct
    return rt


def _x_row(pid='76201', handle='karpathy', text='合成中文正文', images=(), **extra):
    return dict(
        handle=handle,
        id=pid,
        published_at='2026-12-01T01:00:00Z',
        text=text,
        url=f'https://x.com/{handle}/status/{pid}',
        image_urls=list(images),
        **extra,
    )


def _x_collect(tmp_path, *posts):
    inbox = tmp_path / 'inbox'
    inbox.mkdir(parents=True, exist_ok=True)
    payload = dict(
        schema_version=1,
        generated_at='2026-12-01T03:10:00Z',
        checked_handles=X_HANDLES,
        failed_handles=[],
        posts=list(posts),
    )
    (inbox / 'x-posts-20261201T0300Z.json').write_text(json.dumps(payload), encoding='utf-8')
    env = runmod.run(('x',), now=X_NOW, opts=runmod.Options(x_inbox=inbox))
    assert validate_items_envelope(env) == []
    return {item['id'].rsplit(':', 1)[1]: item for item in env['items']}


# ---------- ① 即刻：外层有图 + 原帖有图互不吞并 ----------

def test_01_jike_outer_and_quote_images_stay_decoupled():
    plat = _platform('jike')
    acc = plat['accounts'][0]
    desc = (
        '我自己的配图评论<br>'
        '<img src="https://cdnv2.ruguoapp.com/outer1.jpg?imageMogr2/format/jpeg">'
        '<div class="rsshub-quote">转发 '
        '<a href="https://m.okjike.com/users/ORIG-UUID">@原作者</a>: 原帖也有两张图<br>'
        '<img src="https://cdnv2.ruguoapp.com/quote1.png?imageMogr2/auto-orient">'
        '<img src="https://cdnv2.ruguoapp.com/quote2.png">'
        '</div>'
    )
    items = jike_mod.jike_posts(_jike_rss(('jk01', '转发了: 我自己的配图评论', desc)), plat, acc, NOW.isoformat())
    assert len(items) == 1
    item = items[0]
    assert validate_item(item) == []
    assert [m['url'] for m in item['blogger']['media']] == [
        'https://cdnv2.ruguoapp.com/outer1.jpg?imageMogr2/format/jpeg/thumbnail/1080x%3E'
    ]
    q = item['blogger']['quote']
    assert q['display_name'] == '原作者' and q['handle'] == 'ORIG-UUID'
    assert [m['url'] for m in q['media']] == [
        'https://cdnv2.ruguoapp.com/quote1.png?imageMogr2/auto-orient/thumbnail/1080x%3E',
        'https://cdnv2.ruguoapp.com/quote2.png',
    ]
    assert item['image']['url'] == item['blogger']['media'][0]['url']
    # html_images 默认 limit=4 未被改变
    six_imgs = ''.join(f'<img src="https://img.example/p{i}.jpg">' for i in range(6))
    assert len(html_images(six_imgs)) == 4


# ---------- ② 即刻：<video poster><source src> 与仅 poster 无 src ----------

def test_02_jike_video_source_and_poster_only_for_outer_and_quote():
    plat = _platform('jike')
    acc = plat['accounts'][0]
    desc = (
        '外层带视频<br>'
        '<video poster="https://cdnv2.ruguoapp.com/outer-poster.jpg?imageMogr2/format/jpeg">'
        '<source src="https://media.ruguoapp.com/outer.mp4" type="video/mp4">'
        '</video>'
        '<div class="rsshub-quote">转发 '
        '<a href="https://m.okjike.com/users/VID-ORIG">@视频作者</a>: 原帖仅封面视频<br>'
        '<video poster="https://cdnv2.ruguoapp.com/q-poster.jpg"></video>'
        '</div>'
    )
    item, = jike_mod.jike_posts(_jike_rss(('jk02', '转发了: 外层带视频', desc)), plat, acc, NOW.isoformat())
    assert validate_item(item) == []
    assert item['blogger']['media'] == [{
        'type': 'video',
        'url': 'https://media.ruguoapp.com/outer.mp4',
        'preview_url': 'https://cdnv2.ruguoapp.com/outer-poster.jpg?imageMogr2/format/jpeg/thumbnail/1080x%3E',
    }]
    assert item['blogger']['quote']['media'] == [{
        'type': 'video',
        'url': 'https://cdnv2.ruguoapp.com/q-poster.jpg',
        'preview_url': 'https://cdnv2.ruguoapp.com/q-poster.jpg',
    }]
    assert item['image'] == {'url': item['blogger']['media'][0]['preview_url']}
    pub = site_item(item)
    assert pub is not None and pub['blogger']['quote']['media'] == item['blogger']['quote']['media']


# ---------- ③ 即刻：纯图/纯视频原帖建 quote + 9 图上限 + item.image 兜底 ----------

def test_03_jike_pure_media_quote_nine_image_cap_and_thumb_fallback():
    plat = _platform('jike')
    acc = plat['accounts'][0]
    ten_imgs = ''.join(f'<img src="https://cdnv2.ruguoapp.com/q{i}.jpg">' for i in range(10))
    desc_imgs = (
        '转发一下<div class="rsshub-quote">转发 '
        f'<a href="https://m.okjike.com/users/PURE-IMG">@纯图作者</a>: {ten_imgs}</div>'
    )
    desc_vid = (
        '<div class="rsshub-quote">转发 '
        '<a href="https://m.okjike.com/users/PURE-VID">@纯视频作者</a>: '
        '<video poster="https://cdnv2.ruguoapp.com/pv-cover.jpg" src="https://media.ruguoapp.com/pv.mp4"></video>'
        '</div>'
    )
    items = jike_mod.jike_posts(
        _jike_rss(('jk03a', '转发了: 转发一下', desc_imgs), ('jk03b', '转发了: 一条动态', desc_vid)),
        plat, acc, NOW.isoformat(),
    )
    by_id = {it['id'].rsplit(':', 1)[1]: it for it in items}
    a, b = by_id['jk03a'], by_id['jk03b']
    assert validate_item(a) == [] and validate_item(b) == []

    # 10 张图截断到 9 张，原帖 text == ''，外层无图时 item.image 兜底指向原帖首图
    assert a['blogger']['media'] == []
    assert a['blogger']['quote']['text'] == ''
    assert len(a['blogger']['quote']['media']) == 9
    assert a['blogger']['quote']['media'][-1]['url'].endswith('/q8.jpg')
    assert a['image'] == {'url': 'https://cdnv2.ruguoapp.com/q0.jpg'}

    # 外层无文字、原帖纯视频：quote 保留且 item.image 兜底视频封面，经 site_item 出版不被拦截
    assert b['body'] == '' and b['blogger']['media'] == []
    assert b['blogger']['quote']['text'] == ''
    assert b['blogger']['quote']['media'] == [{
        'type': 'video',
        'url': 'https://media.ruguoapp.com/pv.mp4',
        'preview_url': 'https://cdnv2.ruguoapp.com/pv-cover.jpg',
    }]
    assert b['image'] == {'url': 'https://cdnv2.ruguoapp.com/pv-cover.jpg'}
    assert site_item(a)['blogger']['quote']['media'] == a['blogger']['quote']['media']
    assert site_item(b)['blogger']['quote']['media'] == b['blogger']['quote']['media']


# ---------- ④ 微博：_video 缺直链保留封面 + type/story 识别 + webpage 不误判 + localize_weibo + drop_video 边界 ----------

def test_04_weibo_video_cover_fallback_localization_and_dedup_boundary(tmp_path):
    # 1) object_type='video' 无 mp4 直链但有 page_pic + page_url
    v1 = weibo_mod._video({
        'object_type': 'video',
        'page_pic': {'url': 'http://wx3.sinaimg.cn/orj480/v1-cover.jpg'},
        'page_url': 'https://video.weibo.com/show?fid=1034:111',
        'media_info': {'duration': 15},
    })
    assert v1 == {
        'type': 'video',
        'url': 'https://video.weibo.com/show?fid=1034:111',
        'preview_url': 'https://wx3.sinaimg.cn/orj480/v1-cover.jpg',
        'duration_ms': 15000,
    }
    # 2) type='video' 无 object_type、无 page_url -> url 回退到 cover
    v2 = weibo_mod._video({'type': 'video', 'page_pic': 'https://wx3.sinaimg.cn/orj480/v2-cover.jpg'})
    assert v2 == {
        'type': 'video',
        'url': 'https://wx3.sinaimg.cn/orj480/v2-cover.jpg',
        'preview_url': 'https://wx3.sinaimg.cn/orj480/v2-cover.jpg',
    }
    # 3) object_type='story' 兼容
    v3 = weibo_mod._video({
        'object_type': 'story',
        'page_pic': 'https://wx3.sinaimg.cn/orj480/story-cover.jpg',
        'media_info': {'duration': 6},
    })
    assert v3 == {
        'type': 'video',
        'url': 'https://wx3.sinaimg.cn/orj480/story-cover.jpg',
        'preview_url': 'https://wx3.sinaimg.cn/orj480/story-cover.jpg',
        'duration_ms': 6000,
    }
    # 4) 普通 webpage / article 卡片绝不误判为视频
    assert weibo_mod._video({'object_type': 'webpage', 'page_pic': 'https://wx3.sinaimg.cn/orj480/web.jpg',
                             'page_url': 'https://example.com/a'}) is None
    assert weibo_mod._video({'object_type': 'article', 'type': 'video', 'page_pic': 'https://wx3.sinaimg.cn/orj480/art.jpg'}) is None

    # 5) 边界：外层与原帖均为无直链视频，page_url 仅 query fid 不同 -> 不误删外层不同视频；同 fid 才去重
    plat = _platform('weibo')
    acc = plat['accounts'][0]
    p_diff = _wb_post(
        'WbDiffVid', text='外层不同视频',
        page_info={'object_type': 'video', 'page_pic': 'https://wx3.sinaimg.cn/orj480/outer-v.jpg',
                   'page_url': 'https://video.weibo.com/show?fid=1034:222'},
        rt=_wb_rt('RtVid1', text='原帖视频',
                  page_info={'object_type': 'video', 'page_pic': 'https://wx3.sinaimg.cn/orj480/rt-v.jpg',
                             'page_url': 'https://video.weibo.com/show?fid=1034:111'}),
    )
    p_same = _wb_post(
        'WbSameVid', text='外层镜像视频',
        page_info={'object_type': 'video', 'page_pic': 'https://wx3.sinaimg.cn/orj480/rt-v.jpg',
                   'page_url': 'https://video.weibo.com/show?fid=1034:111'},
        rt=_wb_rt('RtVid2', text='原帖视频',
                  page_info={'object_type': 'video', 'page_pic': 'https://wx3.sinaimg.cn/orj480/rt-v.jpg',
                             'page_url': 'https://video.weibo.com/show?fid=1034:111'}),
    )
    items = weibo_mod.map_posts([p_diff, p_same], plat, acc, NOW.isoformat())
    by = {it['url'].rsplit('/', 1)[1]: it for it in items}
    assert len(by['WbDiffVid']['blogger']['media']) == 1
    assert by['WbDiffVid']['blogger']['media'][0]['url'].endswith('fid=1034:222')
    assert by['WbDiffVid']['blogger']['quote']['media'][0]['url'].endswith('fid=1034:111')
    assert by['WbSameVid']['blogger']['media'] == []
    assert by['WbSameVid']['blogger']['quote']['media'][0]['url'].endswith('fid=1034:111')

    # 6) 配合 localize_weibo 验证视频封面正常本地化
    png = _png_bytes()
    stats = media_mod.localize_weibo([by['WbSameVid']], media_dir=tmp_path / 'media', get=lambda _u: png)
    assert stats['saved'] >= 1
    q_vid = by['WbSameVid']['blogger']['quote']['media'][0]
    assert q_vid['preview_local']['rel'].startswith('weibo/')
    assert Path(q_vid['preview_local']['path']).is_file()
    assert by['WbSameVid']['image_local'] == q_vid['preview_local']


# ---------- ⑤ 微博：纯图/纯视频原帖 + 外层有图保留 & site_item 不拦截 ----------

def test_05_weibo_pure_media_quote_with_outer_media_publishes_cleanly():
    plat = _platform('weibo')
    acc = plat['accounts'][0]
    posts = [
        _wb_post(
            'WbOuterAndPurePicRt',
            text='外层自己配图也转发纯图原帖',
            pics=['https://wx1.sinaimg.cn/large/outer-a.jpg'],
            rt=_wb_rt('RtPurePic', text='', pics=['https://wx2.sinaimg.cn/large/rt-pure-1.jpg',
                                                  'https://wx2.sinaimg.cn/large/rt-pure-2.jpg']),
        ),
        _wb_post(
            'WbPureFwdPureVidRt',
            text='转发微博',
            rt=_wb_rt('RtPureVid', text='', page_info={
                'object_type': 'video',
                'page_pic': 'https://wx3.sinaimg.cn/orj480/rt-pure-vid.jpg',
                'page_url': 'https://video.weibo.com/show?fid=1034:555',
            }),
        ),
    ]
    items = weibo_mod.map_posts(posts, plat, acc, NOW.isoformat())
    by = {it['url'].rsplit('/', 1)[1]: it for it in items}
    for it in items:
        assert validate_item(it) == []

    a = by['WbOuterAndPurePicRt']
    assert [m['url'] for m in a['blogger']['media']] == ['https://wx1.sinaimg.cn/large/outer-a.jpg']
    assert a['blogger']['quote']['text'] == ''
    assert [m['url'] for m in a['blogger']['quote']['media']] == [
        'https://wx2.sinaimg.cn/large/rt-pure-1.jpg',
        'https://wx2.sinaimg.cn/large/rt-pure-2.jpg',
    ]
    pub_a = site_item(a)
    assert pub_a is not None
    assert len(pub_a['blogger']['media']) == 1 and len(pub_a['blogger']['quote']['media']) == 2

    b = by['WbPureFwdPureVidRt']
    assert b['body'] == '' and b['blogger']['quote']['kind'] == 'forward'
    assert b['blogger']['quote']['text'] == ''
    assert b['blogger']['quote']['media'][0]['preview_url'] == 'https://wx3.sinaimg.cn/orj480/rt-pure-vid.jpg'
    assert b['image'] == {'url': 'https://wx3.sinaimg.cn/orj480/rt-pure-vid.jpg'}
    pub_b = site_item(b)
    assert pub_b is not None
    assert pub_b['blogger']['quote']['kind'] == 'forward'
    assert pub_b['blogger']['quote']['media'][0]['type'] == 'video'


# ---------- ⑥ X：x_inbox.py 与 x.py 透传 quote.image_urls / quote.media + 旧包 100% 兼容 ----------

def test_06_x_inbox_and_x_dump_quote_media_and_legacy_compat(tmp_path, monkeypatch):
    # 1) 旧 16 号无媒体收件包 100% 逐字节兼容，零回归
    base_bloggers = runmod.load_bloggers()
    x16 = next(p for p in base_bloggers['platforms'] if p['id'] == 'x')
    roster16 = {'platforms': [dict(x16, accounts=list(x16['accounts'][:16]))]}
    with monkeypatch.context() as mp:
        mp.setattr(runmod, 'load_bloggers', lambda: roster16)
        legacy_env = runmod.run(('x',), now=X_NOW, opts=runmod.Options(x_inbox=X_FIXTURE))
    assert json.dumps(legacy_env, ensure_ascii=False, indent=1, sort_keys=True) + '\n' == (
        X_FIXTURE / 'expected-bloggers.json'
    ).read_text(encoding='utf-8')

    # 2) x_inbox.py：图文引用 + 纯媒体空文本引用 + is_retweet=True 纯媒体转发
    got = _x_collect(
        tmp_path,
        _x_row('76210', text='中文评论引用图文', quote={
            'id': '910', 'handle': 'orig_a', 'name': '作者甲', 'text': '原帖中文',
            'image_urls': ['https://pbs.twimg.com/media/q10a.jpg'],
            'media': [{'type': 'video', 'preview_url': X_COVER, 'url': X_MP4, 'duration_ms': 4200},
                      {'type': 'photo', 'url': 'https://pbs.twimg.com/media/q10b.jpg'}],
        }),
        _x_row('76211', text='引用纯图原帖', quote={
            'id': '911', 'handle': 'orig_b', 'name': '作者乙', 'text': '',
            'image_urls': ['https://pbs.twimg.com/media/q11.jpg'],
        }),
        _x_row('76212', text='', is_retweet=True, quote={
            'id': '912', 'handle': 'orig_c', 'name': '作者丙', 'text': 'https://t.co/onlymedia',
            'media': [{'type': 'gif', 'preview_url': X_COVER}],
        }),
    )
    c10, c11, c12 = got['76210'], got['76211'], got['76212']
    assert c10['blogger']['quote']['media'] == [
        {'type': 'image', 'url': 'https://pbs.twimg.com/media/q10a.jpg'},
        {'type': 'video', 'url': X_MP4, 'preview_url': X_COVER, 'duration_ms': 4200},
        {'type': 'image', 'url': 'https://pbs.twimg.com/media/q10b.jpg'},
    ]
    assert c10['image'] == {'url': 'https://pbs.twimg.com/media/q10a.jpg'}

    assert c11['blogger']['quote']['text'] == ''
    assert c11['blogger']['quote']['media'] == [{'type': 'image', 'url': 'https://pbs.twimg.com/media/q11.jpg'}]
    assert c11['image'] == {'url': 'https://pbs.twimg.com/media/q11.jpg'}
    assert site_item(c11)['blogger']['quote']['media'] == c11['blogger']['quote']['media']

    assert c12['body'] == '' and c12['blogger']['quote']['kind'] == 'forward'
    assert c12['blogger']['quote']['text'] == ''
    assert c12['blogger']['quote']['media'] == [{'type': 'gif', 'url': X_COVER, 'preview_url': X_COVER}]
    assert c12['image'] == {'url': X_COVER}
    pub12 = site_item(c12)
    assert pub12 is not None and pub12['blogger']['quote']['media'] == c12['blogger']['quote']['media']

    # 3) x.py：dump 模式透传 quote.media（含纯媒体原帖）、item.image 兜底，且保持 3 参数 _quote 向后兼容
    posts = {
        '100': {'id': '100', 'author_id': '1', 'text': '中文评论看图', 'created_at': '2026-12-01T01:00:00Z',
                'conversation_id': '100', '_main': True, 'referenced_tweets': [{'type': 'quoted', 'id': '200'}]},
        '200': {'id': '200', 'author_id': '2', 'text': 'https://t.co/purepic', 'created_at': '2026-12-01T00:00:00Z',
                'attachments': {'media_keys': ['m1', 'm2']}},
    }
    users = {
        '1': {'id': '1', 'username': 'karpathy', 'name': 'Karpathy'},
        '2': {'id': '2', 'username': 'orig_x', 'name': 'Orig X'},
    }
    media = {
        'm1': {'media_key': 'm1', 'type': 'photo', 'url': 'https://pbs.twimg.com/media/dump1.jpg', 'width': 800, 'height': 600},
        'm2': {'media_key': 'm2', 'type': 'video', 'preview_image_url': X_COVER, 'duration_ms': 3000,
               'variants': [{'content_type': 'video/mp4', 'bit_rate': 832000, 'url': X_MP4}]},
    }
    # 3 参数旧调用不报错
    legacy_q = x_mod._quote(posts['100'], posts, users)
    assert legacy_q is not None and legacy_q['handle'] == 'orig_x'

    plat_x = {'id': 'x', 'accounts': [{'handle': 'karpathy', 'name': 'Karpathy'}]}
    x_item, = x_mod.x_posts((posts, users, media), plat_x, NOW.isoformat())['karpathy']
    assert validate_item(x_item) == []
    assert x_item['blogger']['quote']['text'] == ''
    assert x_item['blogger']['quote']['media'] == [
        {'type': 'image', 'url': 'https://pbs.twimg.com/media/dump1.jpg'},
        {'type': 'video', 'url': X_MP4, 'preview_url': X_COVER, 'duration_ms': 3000},
    ]
    assert x_item['image'] == {'url': 'https://pbs.twimg.com/media/dump1.jpg'}
    assert site_item(x_item)['blogger']['quote']['media'] == x_item['blogger']['quote']['media']


# ---------- ⑦ 安全红队：恶意协议 100% 被拒 + 未译英文 quote 带 media 绝不绕过中文门禁 ----------

HOSTILE_URLS = (
    'javascript:alert(1)',
    'file:///etc/passwd',
    'data:image/svg+xml,<svg onload=alert(1)>',
    'ftp://evil.example/a.jpg',
    'blob:https://evil.example/123',
    'vbscript:msgbox(1)',
    'https://user:pass@evil.com/a.jpg',
)


def test_07_security_redteam_blocks_hostile_protocols_and_untranslated_english(tmp_path):
    # 1) 即刻 / common HTML 提取：恶意协议与带凭据 URL 100% 被拒
    bad_html = ''.join(
        f'<img src="{u}"><video src="{u}" poster="{u}"><source src="{u}"></video>'
        for u in HOSTILE_URLS
    )
    assert html_images(bad_html, 'https://m.okjike.com/', limit=9) == []
    assert html_videos(bad_html, 'https://m.okjike.com/', limit=9) == []

    plat_jk = _platform('jike')
    desc = (
        f'正常中文<div class="rsshub-quote">转发 <a href="https://m.okjike.com/users/U1">@人</a>: {bad_html}</div>'
    )
    jk_item, = jike_mod.jike_posts(_jike_rss(('jk07', '转发了: 正常中文', desc)), plat_jk, plat_jk['accounts'][0], NOW.isoformat())
    assert jk_item['blogger']['quote'] is None and jk_item['blogger']['media'] == []

    # 2) 微博 _https / _video / _pic 拒绝全部恶意与凭据 URL
    for u in HOSTILE_URLS:
        assert weibo_mod._https(u) is None
        assert weibo_mod._video({'object_type': 'video', 'page_pic': u, 'media_info': {'mp4_720p_mp4': u}}) is None
        assert weibo_mod._pic({'largest': {'url': u}}) is None

    # 3) X inbox & x.py 拒绝全部恶意与凭据 URL
    got = _x_collect(
        tmp_path,
        _x_row('76270', text='中文评论', quote={
            'id': '970', 'handle': 'orig_s', 'text': '合法中文',
            'image_urls': list(HOSTILE_URLS),
            'media': [{'type': 'image', 'url': u} for u in HOSTILE_URLS]
                     + [{'type': 'video', 'preview_url': u, 'url': u} for u in HOSTILE_URLS],
        }),
        _x_row('76271', text='纯恶意纯媒体引用应被丢弃', quote={
            'id': '971', 'handle': 'orig_s2', 'text': '',
            'image_urls': list(HOSTILE_URLS),
        }),
    )
    assert 'media' not in got['76270']['blogger']['quote']
    assert got['76271']['blogger']['quote'] is None

    posts = {
        '70': {'id': '70', 'author_id': '1', 'text': '中文评论', 'created_at': '2026-12-01T01:00:00Z',
               'conversation_id': '70', '_main': True, 'referenced_tweets': [{'type': 'quoted', 'id': '71'}]},
        '71': {'id': '71', 'author_id': '2', 'text': '', 'created_at': '2026-12-01T00:00:00Z',
               'attachments': {'media_keys': [f'bad{i}' for i in range(len(HOSTILE_URLS))]}},
    }
    users = {'1': {'id': '1', 'username': 'karpathy'}, '2': {'id': '2', 'username': 'orig'}}
    media = {f'bad{i}': {'media_key': f'bad{i}', 'type': 'photo', 'url': u} for i, u in enumerate(HOSTILE_URLS)}
    x_clean, = x_mod.x_posts((posts, users, media), {'id': 'x', 'accounts': [{'handle': 'karpathy', 'name': 'K'}]}, NOW.isoformat())['karpathy']
    assert x_clean['blogger']['quote'] is None

    # 4) chinese_news 兜底清洗：直注恶意 URL 到 quote.media 全部被拒
    hostile_post = {
        'id': 'x-karpathy:76272', 'kind': 'post', 'channel': None, 'source_id': 'x-karpathy', 'source_name': 'K',
        'title': '', 'summary': '', 'body': '', 'url': 'https://x.com/karpathy/status/76272', 'image': None,
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'und',
        'blogger': {
            'platform': 'x', 'handle': 'karpathy', 'display_name': 'K', 'media': [],
            'quote': {
                'handle': 'orig', 'display_name': 'Orig', 'text': '',
                'media': [{'type': 'image', 'url': u} for u in HOSTILE_URLS],
            },
        },
    }
    assert site_item(hostile_post) is None

    # 5) 未译英文 quote 即使带合法 media，绝不绕过中文门禁
    en_text = 'This is an untranslated English quote that must never leak to public Chinese pages.'
    base_en_quote = {
        'handle': 'en_author', 'display_name': 'EN', 'text': en_text,
        'media': [{'type': 'image', 'url': 'https://pbs.twimg.com/media/safe.jpg'}],
    }
    # 5a) 纯转发未译英文 + media -> 整条拦下（block_item）
    en_fwd = {
        'id': 'x-karpathy:76273', 'kind': 'post', 'channel': None, 'source_id': 'x-karpathy', 'source_name': 'K',
        'title': '', 'summary': '', 'body': '', 'url': 'https://x.com/karpathy/status/76273',
        'image': {'url': 'https://pbs.twimg.com/media/safe.jpg'},
        'published_at': NOW.isoformat(), 'fetched_at': NOW.isoformat(), 'lang': 'und',
        'blogger': {'platform': 'x', 'handle': 'karpathy', 'display_name': 'K', 'media': [],
                    'quote': {**base_en_quote, 'kind': 'forward'}},
    }
    assert site_item(en_fwd) is None

    # 5b) 带中文评论引用未译英文 + media -> 仅出 translation_pending 占位，不泄漏英文原句
    en_with_comment = {
        **en_fwd,
        'id': 'x-karpathy:76274', 'url': 'https://x.com/karpathy/status/76274',
        'summary': '博主写了中文评语。', 'body': '博主写了中文评语。', 'lang': 'zh',
        'blogger': {'platform': 'x', 'handle': 'karpathy', 'display_name': 'K', 'media': [], 'quote': base_en_quote},
    }
    pub_comment = site_item(en_with_comment)
    assert pub_comment is not None
    assert pub_comment['blogger']['quote'].get('translation_pending') is True
    assert pub_comment['blogger']['quote']['text'] == ''
    assert en_text not in json.dumps(pub_comment, ensure_ascii=False)

    # 5c) 无评论无外层媒体引用未译英文 + media（含缩略图兜底） -> quote strip 后不放行空壳卡
    en_bare_quote = {
        **en_fwd,
        'id': 'x-karpathy:76275', 'url': 'https://x.com/karpathy/status/76275',
        'blogger': {'platform': 'x', 'handle': 'karpathy', 'display_name': 'K', 'media': [], 'quote': base_en_quote},
    }
    assert site_item(en_bare_quote) is None


# ---------- ⑧ 端到端出版回归：site_item + builder.build 全链路验证 ----------

def test_08_end_to_end_builder_publishes_quote_media_for_jike_weibo_x(tmp_path):
    # 1) 即刻图文 + 纯图引用
    jk_plat = _platform('jike')
    jk_acc = jk_plat['accounts'][0]
    jk_item, = jike_mod.jike_posts(
        _jike_rss((
            'jk-e2e', '转发了: 看看这张图',
            '看看这张图<img src="https://cdnv2.ruguoapp.com/e2e-outer.jpg">'
            '<div class="rsshub-quote">转发 <a href="https://m.okjike.com/users/E2E-U">@即刻原帖</a>: '
            '<img src="https://cdnv2.ruguoapp.com/e2e-quote.jpg"></div>',
        )),
        jk_plat, jk_acc, NOW.isoformat(),
    )

    # 2) 微博无直链视频纯媒体转发 + 封面本地化
    wb_plat = _platform('weibo')
    wb_acc = wb_plat['accounts'][0]
    wb_item, = weibo_mod.map_posts(
        [_wb_post(
            'WbE2E', text='转发微博',
            rt=_wb_rt('RtE2E', text='', page_info={
                'object_type': 'video',
                'page_pic': 'https://wx3.sinaimg.cn/orj480/e2e-cover.jpg',
                'page_url': 'https://video.weibo.com/show?fid=1034:888',
                'media_info': {'duration': 10},
            }),
        )],
        wb_plat, wb_acc, NOW.isoformat(),
    )
    media_mod.localize_weibo([wb_item], media_dir=tmp_path / 'local-media', get=lambda _u: _png_bytes())

    # 3) X 收件包纯媒体转发（英文 lang='en' 亦可通过）+ 图文混排已译外文（验证合法 orig_ref）
    x_cards = _x_collect(
        tmp_path / 'x-in',
        _x_row('76281', text='', is_retweet=True, quote={
            'id': '981', 'handle': 'orig_x1', 'name': 'X原作者', 'text': '',
            'image_urls': ['https://pbs.twimg.com/media/e2e-x-rt.jpg'],
        }),
        _x_row('76282', text='An interesting chart worth sharing with everyone today.', quote={
            'id': '982', 'handle': 'orig_x2', 'name': 'X图作者', 'text': '数据图表说明。',
            'image_urls': ['https://pbs.twimg.com/media/e2e-x-q.jpg'],
        }),
    )
    x_rt = dict(x_cards['76281'], lang='en')
    x_tr = dict(
        x_cards['76282'],
        lang='en',
        translated=True,
        translation={
            'title': '',
            'summary': '今天值得分享给大家的一张有趣图表。',
            'body': '今天值得分享给大家的一张有趣图表。',
            'engine': 'synthetic',
            'label': '机器翻译',
        },
    )

    envelope = {
        'schema': ITEMS_SCHEMA,
        'producer': 'bloggers',
        'generated_at': NOW.isoformat(),
        'items': [jk_item, wb_item, x_rt, x_tr],
    }
    assert validate_items_envelope(envelope) == []

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'bloggers.json').write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')
    out_dir = tmp_path / 'site'
    site_builder.build(
        out_dir,
        in_dir,
        now=NOW,
        web_dir=None,
        hot_archive_dir=None,
        brief_archive_dir=None,
    )

    bloggers_data = json.loads((out_dir / 'data' / 'bloggers.json').read_text(encoding='utf-8'))
    assert bloggers_data['items'] == []
    by_id = {}
    for plat_id in ('jike', 'weibo', 'x'):
        page_doc = json.loads((out_dir / 'data' / 'blogger' / plat_id / 'all' / 'page-1.json').read_text(encoding='utf-8'))
        for it in page_doc['items']:
            by_id[it['id']] = it
    assert {jk_item['id'], wb_item['id'], x_rt['id'], x_tr['id']} <= set(by_id)

    # 即刻：外层与 quote.media 分别完整保留
    pub_jk = by_id[jk_item['id']]
    assert pub_jk['blogger']['media'] == [{'type': 'image', 'url': 'https://cdnv2.ruguoapp.com/e2e-outer.jpg'}]
    assert pub_jk['blogger']['quote']['text'] == ''
    assert pub_jk['blogger']['quote']['media'] == [{'type': 'image', 'url': 'https://cdnv2.ruguoapp.com/e2e-quote.jpg'}]
    assert 'orig_ref' not in pub_jk

    # 微博：视频封面已在 site/media/weibo/*.webp 本地化
    pub_wb = by_id[wb_item['id']]
    wb_q_vid = pub_wb['blogger']['quote']['media'][0]
    assert wb_q_vid['type'] == 'video'
    assert wb_q_vid['preview_url'].startswith('media/weibo/')
    assert (out_dir / wb_q_vid['preview_url']).is_file()
    assert 'orig_ref' not in pub_wb

    # X 纯媒体转发：完整保留 quote.media，无越权 orig_ref
    pub_x_rt = by_id[x_rt['id']]
    assert pub_x_rt['blogger']['quote']['kind'] == 'forward'
    assert pub_x_rt['blogger']['quote']['text'] == ''
    assert pub_x_rt['blogger']['quote']['media'] == [{'type': 'image', 'url': 'https://pbs.twimg.com/media/e2e-x-rt.jpg'}]
    assert 'orig_ref' not in pub_x_rt

    # X 已译图文引用：保留 quote.media，且生成合法 orig_ref 文件
    pub_x_tr = by_id[x_tr['id']]
    assert pub_x_tr['blogger']['quote']['media'] == [{'type': 'image', 'url': 'https://pbs.twimg.com/media/e2e-x-q.jpg'}]
    assert isinstance(pub_x_tr.get('orig_ref'), str) and len(pub_x_tr['orig_ref']) == 32
    orig_file = out_dir / 'data' / 'orig' / f'{pub_x_tr["orig_ref"]}.json'
    assert orig_file.is_file()
    orig_payload = json.loads(orig_file.read_text(encoding='utf-8'))
    assert orig_payload['body'] == 'An interesting chart worth sharing with everyone today.'
