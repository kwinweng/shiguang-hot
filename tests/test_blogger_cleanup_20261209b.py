"""博主正文清洗补漏（2026-12-09 公网点测 5 处）：未收录表情、引用卡片短链、热评同套清洗、广告追踪参数、
纯中文帖不标已翻译。全部合成数据。"""
from datetime import datetime

import pytest

from rebang.bloggers import weibo
from rebang.bloggers.common import apply_translation, summary_of
from rebang.chinese_news import site_item
from rebang.contract.schema import load_bloggers

NOW = datetime.fromisoformat('2026-12-09T09:00:00+08:00')
CREATED = 'Tue Dec 08 20:00:00 +0800 2026'
AD = '?mark_id=999_reallog_mark_ad%3A999%7CWeiboADNatural'


def _platform():
    return next(p for p in load_bloggers()['platforms'] if p['id'] == 'weibo')


def _wb(raw, mblogid='Syn001', **extra):
    return {'created_at': CREATED, 'mblogid': mblogid, 'idstr': '5000123',
            'text_raw': raw, 'user': {'idstr': '1560906700', 'screen_name': '合成博主'}, **extra}


def _rt(text='原帖正文，合成样例。', **extra):
    return {'created_at': CREATED, 'mblogid': 'RtSyn1', 'idstr': '4999000111',
            'text_raw': text, 'user': {'idstr': '2222', 'screen_name': '原作者'}, **extra}


def _map(*posts, comments=None):
    platform = _platform()
    return weibo.map_posts(list(posts), platform, platform['accounts'][0], NOW.isoformat(), comments=comments)


def _html_emo(code):
    return f'<img alt="[{code}]" title="[{code}]" src="https://face.t.sinajs.cn/t4/appstyle/expression/ext/normal/x.png" />'


# ---------- 1. 表情代码残留 ----------

@pytest.mark.parametrize('raw, want', [
    ('无法实现.....[开学季]', '无法实现.....'),                 # 已知无 emoji 的表情：删
    ('好赚 多来[开学季][笑哈哈]', '好赚 多来😆'),                 # 新收录的映射
    ('[泪奔][捂脸]', '😭🤦'),
    ('[1] 参考文献 [2]', '[1] 参考文献 [2]'),                     # 编号不动
    ('《三体》[未知表情] [起点s:终点s]', '《三体》[未知表情] [起点s:终点s]'),   # 没证据的 [..] 不猜
    ('http://t.cn/AbC1[doge] 好', 'http://t.cn/AbC1🐶 好'),        # 短链后紧跟的表情照换
    ('https://e.com/?f[ok]=1 [ok]', 'https://e.com/?f[ok]=1 👌'),   # 网址里的 [..] 不动
])
def test_emoticons_known_drop_and_keep(raw, want):
    assert weibo.emoticons(raw) == want


def test_html_proven_unknown_emoticon_is_dropped_only_with_evidence():
    with_html = _wb('新活动[新活动表情] 第[3]条', text='新活动' + _html_emo('新活动表情') + ' 第[3]条')
    without = _wb('新活动[新活动表情] 第[3]条', mblogid='Syn002')
    a, b = _map(with_html, without)
    got = {it['url'].rsplit('/', 1)[1]: it['body'] for it in (a, b)}
    assert got == {'Syn001': '新活动 第[3]条', 'Syn002': '新活动[新活动表情] 第[3]条'}


def test_body_only_emoticon_with_quote_becomes_forward():
    item, = _map(_wb('[并不简单]', retweeted_status=_rt('NeurIPS 合成会场。')))
    assert item['body'] == '' and item['blogger']['quote']['kind'] == 'forward'
    assert site_item(item) is not None


# ---------- 2. 引用卡片同一套清洗 ----------

def test_quote_tcn_expanded_from_outer_url_struct_and_tracking_stripped():
    rt = _rt('欣赏一下合成会场。 http://t.cn/RBQuo1 配图 http://t.cn/RBQuo2[允悲]')
    w = _wb('看看', retweeted_status=rt,
            url_struct=[{'short_url': 'http://t.cn/RBQuo1', 'long_url': 'https://example.com/venue'},
                        {'short_url': 'http://t.cn/RBQuo2', 'long_url': 'https://photo.weibo.com/h5/p/1' + AD}])
    item, = _map(w)
    assert item['blogger']['quote']['text'] == '欣赏一下合成会场。 https://example.com/venue 配图 https://photo.weibo.com/h5/p/1🥲'


def test_quote_unresolved_tcn_kept_as_link_and_unsafe_never_expanded():
    rt = _rt('原帖 http://t.cn/RBNoMap 坏 http://t.cn/RBBad1',
             url_struct=[{'short_url': 'http://t.cn/RBBad1', 'long_url': 'javascript:alert(1)'}])
    item, = _map(_wb('评一句', retweeted_status=rt))
    assert item['blogger']['quote']['text'] == '原帖 http://t.cn/RBNoMap 坏 http://t.cn/RBBad1'


# ---------- 3. 热评同一套清洗 ----------

def _row(text, cid, like=1, html=None):
    row = {'text_raw': text, 'idstr': cid, 'like_counts': like, 'user': {'idstr': '9' + cid, 'screen_name': '路人' + cid}}
    if html:
        row['text'] = html
    return row


def test_parse_comments_cleans_chain_emoticons_tcn_and_tracking():
    rows = weibo.parse_comments({'data': [
        _row('//@高飞:不可思议。', '1', like=99),                              # 只剩转发链：不出
        _row('你也配！[并不简单]懂了么？//@高飞:不可思议。', '2', like=50),
        _row('好赚[doge] 图片评论 http://t.cn/AXPic1', '3', like=10,
             html='好赚' + _html_emo('doge')),
        _row('新表情[某活动]', '4', like=5, html='新表情' + _html_emo('某活动')),
    ] + [{**_row('图片评论 http://t.cn/AXPic1', '5', like=1),
          'url_struct': [{'short_url': 'http://t.cn/AXPic1', 'long_url': 'https://photo.weibo.com/h5/comment/compic_id/1' + AD}]}]})
    assert [r['text'] for r in rows] == ['你也配！懂了么？', '好赚🐶 图片评论 http://t.cn/AXPic1', '新表情',
                                         '图片评论 https://photo.weibo.com/h5/comment/compic_id/1']


def test_stale_cached_comments_recleaned_at_publication():
    w = _wb('正文')
    cached = {'5000123': {'fetched_at': 1, 'comments': [
        {'handle': '1', 'text': '//@karminski-牙医:原话'},
        {'handle': '2', 'text': '奸臣干奸臣的活[不愧是你]'},
        {'handle': '3', 'text': '价格小贵[笑cry][笑cry] http://t.cn/AXH1'},
        {'handle': '4', 'text': '你看。//@karminski-牙医:Gemini 绝对的…'},
        {'handle': '5', 'text': '图 https://photo.weibo.com/h5/c/1' + AD},
    ]}}
    item, = _map(w, comments=cached)
    assert [c['text'] for c in item['blogger']['comments']] == [
        '奸臣干奸臣的活', '价格小贵😂😂 http://t.cn/AXH1', '你看。', '图 https://photo.weibo.com/h5/c/1']
    assert [c['text'] for c in site_item(item)['blogger']['comments']][0] == '奸臣干奸臣的活'


# ---------- 4. 广告追踪参数 ----------

@pytest.mark.parametrize('raw, want', [
    ('配图 https://photo.weibo.com/h5/comment/compic_id/1022:23' + AD, '配图 https://photo.weibo.com/h5/comment/compic_id/1022:23'),
    ('x https://a.com/p?id=1&mark_id=2&b=3#f，好', 'x https://a.com/p?id=1&b=3#f，好'),
    ('x https://a.com/p?id=1&src=mark_ad_x', 'x https://a.com/p?id=1'),
    ('x https://a.com/p?id=1&b=2 原样', 'x https://a.com/p?id=1&b=2 原样'),      # 没有追踪参数：一个字不动
    ('mark_id=1 不是链接', 'mark_id=1 不是链接'),
])
def test_strip_tracking(raw, want):
    assert weibo.strip_tracking(raw) == want


def test_body_tracking_link_cleaned_and_meaningful_links_kept():
    w = _wb('体验一般 https://photo.weibo.com/h5/comment/compic_id/1022:ab' + AD
            + '\n试听 英文 http://t.cn/AudEn1\n试听 日文 http://t.cn/AudJa1',
            url_struct=[{'short_url': 'http://t.cn/AudEn1', 'long_url': 'https://music.example.com/s?id=1'}])
    item, = _map(w)
    assert item['body'] == ('体验一般 https://photo.weibo.com/h5/comment/compic_id/1022:ab\n'
                            '试听 英文 https://music.example.com/s?id=1\n试听 日文 http://t.cn/AudJa1')


# ---------- 5. 纯中文帖不标已翻译，外文闸门不变 ----------

class _EchoTranslator:
    def __init__(self, out=None):
        self.out = out

    def translate_detailed(self, texts, lang, kinds=None):
        return ([self.out or t for t in texts], 'test-engine')


def _post(body, lang):
    return {'kind': 'post', 'lang': lang, 'title': '', 'summary': summary_of(body), 'body': body}


def test_apply_translation_identical_output_is_not_a_translation():
    item = apply_translation(_post('那你们呢主义', 'mul'), _EchoTranslator())
    assert item['translated'] is False and 'translation' not in item
    foreign = apply_translation(_post('Whataboutism', 'en'), _EchoTranslator('那你们呢主义'))
    assert foreign['translated'] is True and foreign['translation']['body'] == '那你们呢主义'


def _site_post(body, lang, translation=None):
    from tests.rebang_site_testdata import site_items
    raw = dict(site_items()[-1], title='', lang=lang, body=body, summary=summary_of(body))
    if translation is not None:
        raw.update(translated=True, translation={'title': '', 'summary': summary_of(translation), 'body': translation,
                                                 'engine': 'test', 'label': '机器翻译'})
    return raw


@pytest.mark.parametrize('lang', ['zh', 'mul'])
def test_native_chinese_post_with_stale_identity_translation_not_marked(lang):
    out = site_item(_site_post('那你们呢主义', lang, translation='那你们呢主义'))
    assert out is not None and out['translated'] is False and 'translation' not in out


def test_foreign_post_gate_unchanged():
    english = 'So what about you guys, this is whataboutism at its finest.'
    out = site_item(_site_post(english, 'en', translation='那你们呢主义，这是最典型的。'))
    assert out['translated'] is True and out['body'] == '那你们呢主义，这是最典型的。'
    assert site_item(_site_post(english, 'en')) is None                         # 没译文照旧不上架
    assert site_item(_site_post(english, 'en', translation=english)) is None    # 「译文」还是英文照旧不上架
