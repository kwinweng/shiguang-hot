"""博主盘点 2026-12-09 小修回归：X7 无标题帖不出合成标题、X8 占位符、W1 转发链、W2 表情、W3 t.cn、G2 微信读书兜底正文。
全部合成数据。"""
import json
from datetime import datetime

import pytest

from rebang.bloggers import weibo, weread
from rebang.bloggers.common import summary_of
from rebang.bloggers.x import normalize_post_text
from rebang.chinese_news import site_item
from rebang.contract.schema import load_bloggers, validate_item

NOW = datetime.fromisoformat('2026-12-09T09:00:00+08:00')
CREATED = 'Tue Dec 08 20:00:00 +0800 2026'


def _platform(pid):
    return next(p for p in load_bloggers()['platforms'] if p['id'] == pid)


def _account(pid):
    return _platform(pid)['accounts'][0]


def _wb(text, mblogid='Abc123', **extra):
    return {'created_at': CREATED, 'mblogid': mblogid, 'idstr': '5000' + str(abs(hash(mblogid)) % 10000),
            'text_raw': text, 'user': {'idstr': '1560906700', 'screen_name': '合成博主'}, **extra}


def _rt(text='原帖正文，合成样例。', **extra):
    return {'created_at': CREATED, 'mblogid': 'RtOrig1', 'idstr': '4999000111',
            'text_raw': text, 'user': {'idstr': '2222', 'screen_name': '原作者'}, **extra}


def _map(*posts):
    return weibo.map_posts(list(posts), _platform('weibo'), _account('weibo'), NOW.isoformat())


# ---------- X7 ----------

def _untitled_post(**kw):
    from tests.rebang_site_testdata import site_items
    raw = dict(site_items()[-1], title='', lang='en',
               body='The synthetic post has complete English prose. ' * 8, **kw)
    raw['summary'] = summary_of(raw['body'])
    return raw


def test_x7_translated_untitled_post_has_no_synthesized_title():
    raw = _untitled_post(translated=True,
                         translation={'title': '合成译文标题', 'summary': '已经翻译完成的完整正文。',
                                      'body': '已经翻译完成的完整正文。', 'engine': 'test', 'label': '机器翻译'})
    out = site_item(raw)
    assert out is not None and out['translated'] is True
    assert out['title'] == '' and out['translation']['title'] == ''
    assert out['body'] == '已经翻译完成的完整正文。'


def test_x7_native_untitled_post_still_untitled_and_titled_post_keeps_title():
    from tests.rebang_site_testdata import site_items
    native = dict(site_items()[-1], title='', lang='zh', body='合成中文帖子正文，没有标题。')
    native['summary'] = summary_of(native['body'])
    assert site_item(native)['title'] == ''
    titled = dict(native, title='原帖自带的标题')
    assert site_item(titled)['title'] == '原帖自带的标题'


def test_x7_untranslated_foreign_untitled_post_still_blocked():
    assert site_item(_untitled_post()) is None    # 翻译闸门判定不变


# ---------- X8 ----------

@pytest.mark.parametrize('raw, want', [
    ('￼ 澳洲麦当劳的 Wi-Fi', '澳洲麦当劳的 Wi-Fi'),
    ('a�b￼', 'ab'),
    ('￼�', ''),
    ('line1\n￼\nline2', 'line1\n\nline2'),
    ('&amp;￼', '&'),
])
def test_x8_normalize_post_text_drops_placeholders(raw, want):
    assert normalize_post_text(raw) == want


# ---------- W1 ----------

@pytest.mark.parametrize('raw, own, chain', [
    ('我的看法//@甲:他的话//@乙:更早的话', '我的看法', '//@甲:他的话\n//@乙:更早的话'),
    ('回复@顾扯淡:同意你//@顾扯淡:原来的话', '同意你', '回复@顾扯淡:\n//@顾扯淡:原来的话'),
    ('回复@某人：只是回复', '只是回复', '回复@某人：'),
    ('//@甲:只有链', '', '//@甲:只有链'),
    ('看这个 https://example.com//path 和 http://@x:1', '看这个 https://example.com//path 和 http://@x:1', ''),
    ('a // b //@ 没冒号', 'a // b //@ 没冒号', ''),
    ('正文里提到回复@甲:不在开头', '正文里提到回复@甲:不在开头', ''),
])
def test_w1_split_forward_chain(raw, own, chain):
    assert weibo.split_forward_chain(raw) == (own, chain)


def test_w1_map_posts_moves_chain_and_keeps_it_through_publication():
    item, = _map(_wb('回复@顾扯淡:说得对[赞]//@顾扯淡:原来的话[笑cry]', retweeted_status=_rt()))
    assert item['body'] == '说得对👍' and item['summary'] == '说得对👍'
    assert item['blogger']['forward_chain'] == '回复@顾扯淡:\n//@顾扯淡:原来的话😂'
    assert validate_item(item) == []
    out = site_item(item)
    assert out['blogger']['forward_chain'] == '回复@顾扯淡:\n//@顾扯淡:原来的话😂'
    assert out['body'] == '说得对👍'


def test_w1_pure_chain_forward_becomes_forward_with_chain():
    item, = _map(_wb('//@甲:中间人的转发语', retweeted_status=_rt()))
    assert item['body'] == '' and item['blogger']['quote']['kind'] == 'forward'
    assert item['blogger']['forward_chain'] == '//@甲:中间人的转发语'


def test_w1_chain_without_quote_stays_in_body_not_lost():
    item, = _map(_wb('//@甲:原帖删了，只剩转发语'))
    assert item['body'] == '//@甲:原帖删了，只剩转发语' and 'forward_chain' not in item['blogger']


def test_w1_no_chain_no_field():
    item, = _map(_wb('普通原创微博'))
    assert 'forward_chain' not in item['blogger']


def test_w1_schema_rejects_non_string_chain():
    item, = _map(_wb('普通原创微博'))
    item['blogger']['forward_chain'] = ['x']
    assert any('forward_chain' in e for e in validate_item(item))
    item['blogger']['forward_chain'] = None
    assert validate_item(item) == []


def test_w1_publication_drops_untranslated_foreign_chain():
    item, = _map(_wb('中文的看法//@someone:This is a long untranslated English sentence about things.',
                     retweeted_status=_rt()))
    assert item['blogger']['forward_chain'].startswith('//@someone')
    out = site_item(item)
    assert out is not None and 'forward_chain' not in out['blogger']


# ---------- W2 ----------

@pytest.mark.parametrize('raw, want', [
    ('[笑cry][允悲]', '😂🥲'),
    ('[doge] 好的[ok]', '🐶 好的👌'),
    ('[未知表情]保留', '[未知表情]保留'),
    ('[1] 参考文献 [笑cry', '[1] 参考文献 [笑cry'),
    ('[[赞]]', '[👍]'),
])
def test_w2_emoticons(raw, want):
    assert weibo.emoticons(raw) == want


def test_w2_applies_to_quote_and_comments():
    item, = _map(_wb('看[思考]', retweeted_status=_rt('原帖[哈哈]')))
    assert item['body'] == '看🤔' and item['blogger']['quote']['text'] == '原帖😄'
    rows = weibo.parse_comments({'data': [{'text_raw': '赞同[赞]', 'user': {'idstr': '9', 'screen_name': '路人'}}]})
    assert rows[0]['text'] == '赞同👍'


# ---------- W3 ----------

VIDEO_PAGE = {'object_type': 'video', 'page_id': '1034:77', 'short_url': 'http://t.cn/VIDEO01',
              'media_info': {'mp4_720p_mp4': 'https://f.video.weibocdn.com/o0/v.mp4'}}


def test_w3_video_tcn_dropped_others_expanded():
    w = _wb('不许这么用AI⋯⋯ http://t.cn/VIDEO01 看文章 http://t.cn/ART001 还有 https://t.cn/UNKNOWN',
            page_info=VIDEO_PAGE,
            url_struct=[{'short_url': 'http://t.cn/VIDEO01', 'page_id': '1034:77', 'long_url': 'https://video.weibo.com/x'},
                        {'short_url': 'http://t.cn/ART001', 'long_url': 'https://example.com/a?b=1'}])
    item, = _map(w)
    assert item['body'] == '不许这么用AI⋯⋯ 看文章 https://example.com/a?b=1 还有 https://t.cn/UNKNOWN'
    assert item['blogger']['media'][0]['type'] == 'video'


def test_w3_video_tcn_dropped_even_without_url_struct():
    item, = _map(_wb('视频 http://t.cn/VIDEO01', page_info=VIDEO_PAGE))
    assert item['body'] == '视频'


def test_w3_quote_card_tcn_dropped_and_unsafe_long_url_kept_short():
    w = _wb('看原帖 http://t.cn/RT0001 坏链 http://t.cn/BAD001', retweeted_status=_rt(),
            url_struct=[{'short_url': 'http://t.cn/RT0001', 'long_url': 'https://weibo.com/2222/RtOrig1'},
                        {'short_url': 'http://t.cn/BAD001', 'long_url': 'javascript:alert(1)'}])
    item, = _map(w)
    assert item['body'] == '看原帖 坏链 http://t.cn/BAD001'


def test_w3_non_video_page_card_link_is_expanded_not_dropped():
    page = {'object_type': 'article', 'page_id': '2309:1', 'short_url': 'http://t.cn/CARD01'}
    w = _wb('长文 http://t.cn/CARD01', page_info=page,
            url_struct=[{'short_url': 'http://t.cn/CARD01', 'page_id': '2309:1', 'long_url': 'https://weibo.com/ttarticle/p/show?id=1'}])
    item, = _map(w)
    assert item['body'] == '长文 https://weibo.com/ttarticle/p/show?id=1'


# ---------- G2 ----------

CONTENT_HTML = """<html><head><meta property="og:url" content="https://mp.weixin.qq.com/s/tok" /></head>
<body><div id="meta">原创 作者 2026-12-08</div>
<div class="rich_media_content" id="js_content">
<p>第一段：合成公众号正文。</p>
<p><img data-src="https://mmbiz.qpic.cn/mmbiz_jpg/fake/0?wx_fmt=jpeg" data-w="1080" data-ratio="0.5" class="rich_pages"></p>
<h2>小标题</h2><p>第二段内容。</p>
</div><script>var ori_create_time: '1765195200';</script>
<script>ori_create_time: '1765195200'</script></body></html>"""


def _cover_get(url, session=None, timeout=25):
    if '/web/mp/articles' in url:
        raise weread.WereadError('api_-2041')
    return {'reviewId': 'MP_WXS_1_tok', 'title': '合成兜底文章', 'name': '合成号', 'pic': 'https://mmbiz.qpic.cn/cover.jpg'}


def _wechat_account():
    return {'handle': 'synthetic', 'name': '合成号', 'book_id': 'MP_WXS_1'}


def test_g2_cover_fallback_keeps_body_blocks_and_summary():
    posts, via = weread.wechat_posts(_wechat_account(), _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
                                     get=_cover_get, get_text=lambda url, session=None: CONTENT_HTML)
    assert via == 'cover'
    post, = posts
    assert [b['type'] for b in post['blocks']] == ['p', 'img', 'h', 'p']
    assert post['blocks'][1]['src'].startswith('https://mmbiz.qpic.cn/') and post['blocks'][1]['width'] == 1080
    assert post['summary'].startswith('第一段：合成公众号正文。') and '原创' not in post['body']
    assert post['body'] == '第一段：合成公众号正文。\n\n小标题\n\n第二段内容。'
    assert validate_item(post) == []


@pytest.mark.parametrize('html', [
    "<html><script>ori_create_time: '1765195200'</script></html>",
    "<html><div id='js_content'></div><script>ori_create_time: '1765195200'</script></html>",
    "<html><p>js_content 只是字样</p><script>ori_create_time: '1765195200'</script></html>",
])
def test_g2_no_body_container_keeps_old_shape(html):
    posts, _ = weread.wechat_posts(_wechat_account(), _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
                                   get=_cover_get, get_text=lambda url, session=None: html)
    post, = posts
    assert post['body'] == '' and post['summary'] == '' and 'blocks' not in post


def test_g2_single_paragraph_body_stays_plain_text():
    html = "<div id=js_content><p>只有一段。</p></div><script>ori_create_time: '1765195200'</script>"
    posts, _ = weread.wechat_posts(_wechat_account(), _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
                                   get=_cover_get, get_text=lambda url, session=None: html)
    assert posts[0]['body'] == '只有一段。' and 'blocks' not in posts[0]


# ---------- R1 复核修复 ----------

@pytest.mark.parametrize('outer', ['转发微博', '太好看了', ''])
def test_r1_b1_quote_whose_text_is_only_video_link_keeps_quote(outer):
    rt = _rt('http://t.cn/VIDEO01', page_info=VIDEO_PAGE,
             url_struct=[{'short_url': 'http://t.cn/VIDEO01', 'page_id': '1034:77', 'long_url': 'https://video.weibo.com/x'}])
    item, = _map(_wb(outer, retweeted_status=rt))
    q = item['blogger']['quote']
    assert q is not None and q['handle'] == '2222' and q['display_name'] == '原作者'
    assert q['url'] == 'https://weibo.com/2222/RtOrig1' and q['text']
    assert q['media'][0]['type'] == 'video' and item['blogger']['media'] == []
    if outer in ('转发微博', ''):
        assert q['kind'] == 'forward' and item['body'] == ''
    else:
        assert 'kind' not in q and item['body'] == '太好看了'
    assert validate_item(item) == []


def test_r1_b1_quote_with_text_and_video_link_still_drops_link():
    rt = _rt('原帖说明 http://t.cn/VIDEO01', page_info=VIDEO_PAGE)
    item, = _map(_wb('看看', retweeted_status=rt))
    assert item['blogger']['quote']['text'] == '原帖说明'


@pytest.mark.parametrize('raw, want', [
    # 简单版：每段和正文同一道翻译闸门，没过的段不显示；中文段不被连带删除；昵称不参与判定
    ('说得对//@bob:good', None),
    ('说得对//@bob:[赞]', '//@bob:👍'),
    ('同意//@keso:iPhone 17 Pro Max 不错//@bob:OK', '//@keso:iPhone 17 Pro Max 不错'),
    ('回复@alice:嗯//@alice:lol 😂', '回复@alice:'),
    ('好//@甲:中文的话//@someone:This is a long untranslated English sentence about things.', '//@甲:中文的话'),
    ('好//@bob:https://example.com/a/very/long/path/with/many/words/in/it',
     '//@bob:https://example.com/a/very/long/path/with/many/words/in/it'),
    ('好//@bob:This is fine//@甲:中文段', '//@甲:中文段'),
    ('说得对//@甲:中文段//@bob:Это очень хорошая статья, всем советую прочитать', '//@甲:中文段'),
    ('说得对//@甲:中文段//@bob:هذه مقالة جيدة جدا أنصح الجميع بقراءتها', '//@甲:中文段'),
    ('说得对//@甲:中文段//@bob:정말 좋은 글입니다 모두에게 추천합니다', '//@甲:中文段'),
    ('说得对//@甲:中文段//@bob:ありがとうございます、みんなにおすすめします', '//@甲:中文段'),
    ('说得对//@bob:Это хорошо', None),
])
def test_r1_b2_chain_judged_per_segment_without_nicknames(raw, want):
    item, = _map(_wb(raw, retweeted_status=_rt()))
    out = site_item(item)
    assert out is not None and out['body'] == raw.split('//@', 1)[0].removeprefix('回复@alice:')
    assert out['blogger'].get('forward_chain') == want


def test_r2_chain_segment_uses_same_gate_as_body():
    from rebang.chinese_news import _native_optional, _public_optional
    # 含汉字的日文句子正文闸门本来就放行（与 main 一致），转发链跟正文同口径
    for text in ('good', 'OK', 'This is fine', 'Это очень хорошая статья', '정말 좋은 글입니다', '中文段', '👍',
                 'ありがとうございます', 'これはとても良い記事です'):
        item, = _map(_wb('说得对//@bob:' + text, retweeted_status=_rt()))
        kept = 'forward_chain' in site_item(item)['blogger']
        assert kept == (_public_optional(text) and _native_optional(text)), text


# N1：模块级 _LATIN_WORD 含重音字母，上架结果与 main（7acd5cab）一致
@pytest.mark.parametrize('text, published', [
    ('今天去买了 Pokémon 卡牌，很开心。', True),
    ('我们在 São Paulo 开了一个会。', True),
    ('这款 Hermès 包很贵。', True),
    ('Müller 教授发表了新论文。', True),
    ('José García 获得冠军。', True),
    ('Élysée 宫发布声明。', True),
    ('É ótimo', False),
    ('café à Paris', False),
    ('Un café à Paris est très agréable ce matin.', False),
])
@pytest.mark.parametrize('titled', [False, True])
def test_r2_n1_accented_latin_gate_unchanged(text, published, titled):
    from rebang import chinese_news
    from tests.rebang_site_testdata import site_items
    assert chinese_news._LATIN_WORD.fullmatch('Pokémon') and chinese_news._LATIN_WORD.fullmatch('ÉøÿÀ')
    raw = dict(site_items()[-1], title=text if titled else '', lang='zh', body=text)
    raw['summary'] = summary_of(text)
    assert (site_item(raw) is not None) is published


def test_r1_emoticon_inside_expanded_url_untouched():
    w = _wb('链接 http://t.cn/ART002 [ok]',
            url_struct=[{'short_url': 'http://t.cn/ART002', 'long_url': 'https://e.com/?f[ok]=1'}])
    item, = _map(w)
    assert item['body'] == '链接 https://e.com/?f[ok]=1 👌'


@pytest.mark.parametrize('first', ['原创不易，先说结论：能用。', '2026-12-08 这天发生了一件事。'])
def test_r1_weread_keeps_real_first_paragraph(first):
    html = (f"<div id=js_content><p>{first}</p><p><img data-src='https://mmbiz.qpic.cn/a/0'></p>"
            "</div><script>ori_create_time: '1765195200'</script>")
    posts, _ = weread.wechat_posts(_wechat_account(), _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
                                   get=_cover_get, get_text=lambda url, session=None: html)
    post, = posts
    assert post['body'] == first and [b['type'] for b in post['blocks']] == ['p', 'img']


def test_r1_weread_single_original_paragraph_not_emptied():
    html = "<div id=js_content><p>原创：只有这一段。</p></div><script>ori_create_time: '1765195200'</script>"
    posts, _ = weread.wechat_posts(_wechat_account(), _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
                                   get=_cover_get, get_text=lambda url, session=None: html)
    assert posts[0]['body'] == '原创：只有这一段。'
