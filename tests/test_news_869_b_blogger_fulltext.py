"""Offline unit & red-team tests for PR-869-B:
1. WeRead /web/mp/articles content backfill (budget, throttle, historical blocks skip, per-item failure isolation).
2. sean-goedecke feed_summary empty-summary fallback to stripped html plain-text <=200-char excerpt (strict allowlist).
"""
from datetime import datetime, timedelta, timezone

import pytest

from rebang.bloggers import run as runmod
from rebang.bloggers import weread
from rebang.bloggers.feed import feed_posts
from rebang.bloggers.subscriptions import translate_preview
from rebang.chinese_news import site_item
from rebang.contract import load_bloggers, validate_item, validate_items_envelope
from rebang.translate import Cache, Translator

NOW = datetime.fromisoformat('2026-12-20T20:00:00+08:00')
BASE_EPOCH = int(datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc).timestamp())


def _platform(pid):
    return next(p for p in load_bloggers()['platforms'] if p['id'] == pid)


def _account(pid, handle):
    return next(a for a in _platform(pid)['accounts'] if a['handle'] == handle)


def _articles_payload(entries):
    """Build synthetic /web/mp/articles payload."""
    sub_reviews = []
    for rid, title, ts, abstract, url in entries:
        mp = {'title': title, 'time': ts, 'abstract': abstract, 'pic_url': 'https://mmbiz.qpic.cn/fake/cover.jpg'}
        if url:
            mp['doc_url'] = url
        sub_reviews.append({'review': {'reviewId': rid, 'createTime': ts, 'mpInfo': mp}})
    return {'reviews': [{'subReviews': sub_reviews}]}


def _article_html(rid, body_p1='第一段：独立开发产品复盘与收入拆解。', body_p2='第二段：留存数据与变现策略细节。'):
    return (
        f'<html><body><div id="js_content">'
        f'<h2>{rid} 核心章节</h2>'
        f'<p>{body_p1}</p>'
        f'<p><img data-src="https://mmbiz.qpic.cn/fake/{rid}.jpg" data-w="1080" data-ratio="0.56"/></p>'
        f'<p>{body_p2}</p>'
        f'</div></body></html>'
    )


def _wechat_opts(tmp_path, get, get_text, *, budget=None, pause=0):
    sess = tmp_path / 'weread-session.json'
    weread.save_session('1', 'k', sess)
    o = runmod.Options(pause=pause, translator=Translator(engine='cache', cache=Cache(tmp_path / 'cache.json')))
    o.weread_session = str(sess)
    o.weread_books = tmp_path / 'books.json'
    o.weread_get = get
    o.weread_get_text = get_text
    if budget is not None:
        o.weread_content_budget = budget
    return o


def _public_wechat_rss(*_args, **_kwargs):
    return (
        b'<rss><channel><item>'
        b'<title>\xe5\x90\x88\xe6\x88\x90\xe5\x85\xac\xe5\xbc\x80\xe6\x96\x87</title>'
        b'<link>https://mp.weixin.qq.com/s/pub1</link>'
        b'<pubDate>Sun, 20 Dec 2026 08:00:00 GMT</pubDate>'
        b'<description><![CDATA[<p>\xe5\x85\xac\xe5\xbc\x80\xe5\x85\xac\xe4\xbc\x97\xe5\x8f\xb7\xe6\xad\xa3\xe6\x96\x87\xe3\x80\x82</p>]]></description>'
        b'</item></channel></rss>'
    )


# ---------- 1. WeRead /web/mp/articles content backfill ----------

def test_weread_articles_backfills_blocks_with_default_budget_and_throttle():
    """Production defaults: newest 5 of 8 articles backfilled via /web/mp/content with pause; rest keep abstract."""
    entries = [
        (f'MP_WXS_2399377006_T{i:02d}', f'第 {i} 期周刊', BASE_EPOCH + i * 3600,
         f'39字裸简介占位文本第{i}期仅展示摘要不完整内容', f'https://mp.weixin.qq.com/s/T{i:02d}')
        for i in range(8)
    ]
    payload = _articles_payload(entries)
    content_calls, naps = [], []

    def fake_get(url, session=None, timeout=25):
        assert '/web/mp/articles?' in url
        return payload

    def fake_get_text(url, session=None, timeout=40):
        content_calls.append(url)
        rid = url.split('reviewId=', 1)[1]
        return _article_html(rid)

    account = _account('wechat', '独立开发变现周刊')
    posts, via = weread.wechat_posts(
        account, _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
        get=fake_get, get_text=fake_get_text, limit=10, sleep=naps.append,
    )
    assert via == 'articles'
    assert len(posts) == 8
    assert all(validate_item(p) == [] for p in posts)
    # Default budget is CONTENT_BACKFILL_LIMIT (5), newest first (T07..T03)
    assert len(content_calls) == weread.CONTENT_BACKFILL_LIMIT == 5
    assert [u.split('reviewId=', 1)[1] for u in content_calls] == [f'MP_WXS_2399377006_T0{i}' for i in (7, 6, 5, 4, 3)]
    assert naps == [weread.CONTENT_BACKFILL_PAUSE] * 5
    # Newest 5 have full blocks and full body replacing the 39-char abstract
    for post in posts[:5]:
        assert [b['type'] for b in post['blocks']] == ['h', 'p', 'img', 'p']
        assert '第一段：独立开发产品复盘与收入拆解。' in post['body']
        assert '39字裸简介' not in post['body']
    # Remaining 3 (over budget) keep original abstract cleanly
    for post in posts[5:]:
        assert 'blocks' not in post
        assert post['summary'].startswith('39字裸简介占位文本')


def test_weread_articles_skips_historical_blocks_across_rounds(tmp_path):
    """Multi-round run(): historical review_ids with blocks are reused without refetching; remaining backfill next round."""
    entries = [
        (f'MP_WXS_2399377006_R{i:02d}', f'变现周刊 #{i}', BASE_EPOCH + i * 3600,
         f'原始短简介#{i}', f'https://mp.weixin.qq.com/s/R{i:02d}')
        for i in range(7)
    ]
    payload = _articles_payload(entries)
    calls = []

    def fake_get(url, session=None, timeout=25):
        return payload

    def fake_get_text(url, session=None, timeout=40):
        rid = url.split('reviewId=', 1)[1]
        calls.append(rid)
        return _article_html(rid)

    # Round 1: budget=4 -> fetches R06, R05, R04, R03
    o1 = _wechat_opts(tmp_path, fake_get, fake_get_text, budget=4)
    env1 = runmod.run(('wechat',), http=_public_wechat_rss, now=NOW, opts=o1, sleep=lambda _: None)
    assert validate_items_envelope(env1) == []
    assert calls == ['MP_WXS_2399377006_R06', 'MP_WXS_2399377006_R05', 'MP_WXS_2399377006_R04', 'MP_WXS_2399377006_R03']
    wr1 = [i for i in env1['items'] if i['source_id'] == 'wechat-独立开发变现周刊']
    assert sum(bool(i.get('blocks')) for i in wr1) == 4

    # Round 2: passes previous=env1 -> skips R06..R03, backfills R02, R01, R00, and retains ALL 7 blocks!
    calls.clear()
    o2 = _wechat_opts(tmp_path, fake_get, fake_get_text, budget=4)
    env2 = runmod.run(('wechat',), http=_public_wechat_rss, now=NOW + timedelta(hours=1),
                      previous=env1, opts=o2, sleep=lambda _: None)
    assert validate_items_envelope(env2) == []
    assert calls == ['MP_WXS_2399377006_R02', 'MP_WXS_2399377006_R01', 'MP_WXS_2399377006_R00']
    wr2 = [i for i in env2['items'] if i['source_id'] == 'wechat-独立开发变现周刊']
    assert len(wr2) == 7 and all(len(i.get('blocks') or []) == 4 for i in wr2)
    assert all('第一段：独立开发产品复盘与收入拆解。' in i['body'] for i in wr2)

    # Round 3: all 7 already have historical blocks -> 0 content calls and 0 backfill sleeps
    calls.clear()
    naps = []
    o3 = _wechat_opts(tmp_path, fake_get, fake_get_text, budget=4)
    env3 = runmod.run(('wechat',), http=_public_wechat_rss, now=NOW + timedelta(hours=2),
                      previous=env2, opts=o3, sleep=naps.append)
    assert calls == []
    # Only the per-account 2.0s pause from _platform_wechat (public RSS feeds sleep opts.pause=0), zero 1.5s backfill pauses
    assert [n for n in naps if n > 0] == [2.0]
    wr3 = [i for i in env3['items'] if i['source_id'] == 'wechat-独立开发变现周刊']
    assert len(wr3) == 7 and all(len(i.get('blocks') or []) == 4 for i in wr3)


@pytest.mark.parametrize('err', [
    weread.WereadError('network'),
    weread.WereadError('timeout'),
    weread.WereadError('http_500'),
    weread.WereadError('api_-2041'),
    RuntimeError('unexpected html crash'),
])
def test_weread_articles_single_item_failure_keeps_abstract_and_continues(err):
    """Single article content failure keeps its original abstract and never drags down the account."""
    entries = [
        ('MP_WXS_2399377006_OK', '正常文章', BASE_EPOCH + 100, '正常短简介', 'https://mp.weixin.qq.com/s/OK'),
        ('MP_WXS_2399377006_BAD', '失败文章', BASE_EPOCH + 200, '39字保留原始摘要内容', 'https://mp.weixin.qq.com/s/BAD'),
    ]
    payload = _articles_payload(entries)

    def fake_get_text(url, session=None, timeout=40):
        if 'MP_WXS_2399377006_BAD' in url:
            raise err
        return _article_html('MP_WXS_2399377006_OK')

    posts, via = weread.wechat_posts(
        _account('wechat', '独立开发变现周刊'), _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
        get=lambda *a, **k: payload, get_text=fake_get_text, sleep=lambda _: None,
    )
    assert via == 'articles' and len(posts) == 2
    bad, ok = posts
    assert bad['id'].endswith(':MP_WXS_2399377006_BAD')
    assert bad['summary'] == '39字保留原始摘要内容' and bad['body'] == '39字保留原始摘要内容'
    assert 'blocks' not in bad
    assert ok['id'].endswith(':MP_WXS_2399377006_OK')
    assert len(ok['blocks']) == 4 and '第一段：独立开发产品复盘与收入拆解。' in ok['body']


@pytest.mark.parametrize('abort_code', ['login_expired', 'http_429', 'rate_limited'])
def test_weread_articles_aborts_remaining_backfill_on_auth_or_ratelimit(abort_code):
    """On login_expired or rate limit during content backfill, stop remaining fetches and keep list items."""
    entries = [
        (f'MP_WXS_2399377006_A{i}', f'文章 {i}', BASE_EPOCH + i * 60, f'原摘要 {i}', '')
        for i in range(3)
    ]
    payload = _articles_payload(entries)
    seen = []

    def fake_get_text(url, session=None, timeout=40):
        seen.append(url)
        raise weread.WereadError(abort_code)

    posts, via = weread.wechat_posts(
        _account('wechat', '独立开发变现周刊'), _platform('wechat'), NOW.isoformat(), {'vid': '1', 'skey': 'k'},
        get=lambda *a, **k: payload, get_text=fake_get_text, sleep=lambda _: None,
    )
    assert via == 'articles' and len(posts) == 3
    assert len(seen) == 1  # stopped immediately after first abort error
    assert [p['summary'] for p in posts] == ['原摘要 2', '原摘要 1', '原摘要 0']


def test_weread_articles_red_team_boundaries():
    """Red-team boundaries: missing #js_content, empty/invalid prev blocks, cross-source id, zero/bool budget, single-p, img-only."""
    account = _account('wechat', '独立开发变现周刊')
    platform = _platform('wechat')
    entries = [
        ('MP_WXS_2399377006_EMPTY_HTML', '无正文容器', BASE_EPOCH + 400, '保留无容器简介', ''),
        ('MP_WXS_2399377006_IMG_ONLY', '纯图文章', BASE_EPOCH + 300, '保留纯图简介', ''),
        ('MP_WXS_2399377006_ONE_P', '单段正文', BASE_EPOCH + 200, '旧单段简介', ''),
        ('MP_WXS_2399377006_STALE_PREV', '历史空块需重抓', BASE_EPOCH + 100, '旧空块简介', ''),
    ]
    payload = _articles_payload(entries)
    html_map = {
        'MP_WXS_2399377006_EMPTY_HTML': '<html><div>no container</div></html>',
        'MP_WXS_2399377006_IMG_ONLY': '<div id="js_content"><p><img data-src="https://mmbiz.qpic.cn/fake/only.jpg"/></p></div>',
        'MP_WXS_2399377006_ONE_P': '<div id="js_content"><p>单段完整正文内容足够长。</p></div>',
        'MP_WXS_2399377006_STALE_PREV': _article_html('MP_WXS_2399377006_STALE_PREV'),
    }
    previous_items = [
        # Empty blocks list must NOT skip backfill
        {'id': 'wechat-独立开发变现周刊:MP_WXS_2399377006_STALE_PREV', 'blocks': [], 'body': '旧空块简介'},
        # Malformed blocks list must NOT skip backfill
        {'id': 'wechat-独立开发变现周刊:MP_WXS_2399377006_ONE_P', 'blocks': ['not-a-dict'], 'body': 'bad'},
        # Different source_id with same review_id suffix must NOT collide
        {'id': 'wechat-MacTalk:MP_WXS_2399377006_EMPTY_HTML', 'blocks': [{'type': 'p', 'text': '他号正文'}], 'body': '他号正文'},
    ]
    fetched = []

    def fake_get_text(url, session=None, timeout=40):
        rid = url.split('reviewId=', 1)[1]
        fetched.append(rid)
        return html_map[rid]

    posts, _ = weread.wechat_posts(
        account, platform, NOW.isoformat(), {'vid': '1', 'skey': 'k'},
        get=lambda *a, **k: payload, get_text=fake_get_text,
        previous_items=previous_items, content_budget=10, pause=0, sleep=lambda _: pytest.fail('pause=0 must not sleep'),
    )
    by_rid = {p['id'].split(':', 1)[1]: p for p in posts}
    assert len(fetched) == 4
    # Empty #js_content keeps original abstract without crashing or colliding with MacTalk
    assert by_rid['MP_WXS_2399377006_EMPTY_HTML']['summary'] == '保留无容器简介'
    assert 'blocks' not in by_rid['MP_WXS_2399377006_EMPTY_HTML']
    # Image-only #js_content attaches img block AND keeps original abstract text
    assert by_rid['MP_WXS_2399377006_IMG_ONLY']['blocks'] == [{'type': 'img', 'src': 'https://mmbiz.qpic.cn/fake/only.jpg'}]
    assert by_rid['MP_WXS_2399377006_IMG_ONLY']['summary'] == '保留纯图简介'
    # Single-paragraph #js_content saves block so next round skips re-fetch
    assert by_rid['MP_WXS_2399377006_ONE_P']['blocks'] == [{'type': 'p', 'text': '单段完整正文内容足够长。'}]
    assert by_rid['MP_WXS_2399377006_ONE_P']['body'] == '单段完整正文内容足够长。'
    # Stale empty blocks in previous_items did get backfilled
    assert len(by_rid['MP_WXS_2399377006_STALE_PREV']['blocks']) == 4

    # Zero, negative, or bool budget makes zero /web/mp/content calls
    for zero_budget in (0, -3, False, True):
        called = []
        out, _ = weread.wechat_posts(
            account, platform, NOW.isoformat(), {'vid': '1', 'skey': 'k'},
            get=lambda *a, **k: payload, get_text=lambda u, **k: called.append(u),
            content_budget=zero_budget, pause=0,
        )
        assert called == [] and len(out) == 4


# ---------- 2. sean-goedecke feed_summary empty-summary fallback ----------

def _rss_xml(link, description, content_encoded='', title='Synthetic Engineering Essay'):
    desc_tag = '' if description is None else f'<description><![CDATA[{description}]]></description>'
    content_tag = '' if content_encoded is None else f'<content:encoded><![CDATA[{content_encoded}]]></content:encoded>'
    return (
        f'<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>'
        f'<title>{title}</title><link>{link}</link>'
        f'<pubDate>Sun, 20 Dec 2026 08:00:00 GMT</pubDate>'
        f'{desc_tag}{content_tag}'
        f'<enclosure type="image/jpeg" url="https://example.org/cover.jpg"/>'
        f'</item></channel></rss>'
    )


def test_sean_goedecke_empty_summary_falls_back_to_stripped_200_char_excerpt():
    """sean-goedecke with missing/empty/media-only description falls back to html plain text <= 200 chars, body='', blocks=[]."""
    blog = _platform('blog')
    sean = _account('blog', 'sean-goedecke')
    long_prose = 'Large systems fail in subtle ways when operational invariants drift from code assumptions. ' * 6
    media = '<figure><img src="https://example.org/fig.png"/><figcaption>Caption must be stripped</figcaption></figure>'
    caption = '<div class="wp-caption-text">WP caption stripped</div>'
    content = f'{media}<p>{long_prose}</p>{caption}<script>alert(1)</script>'

    for desc in (None, '', '   ', media, caption):
        [post] = feed_posts(_rss_xml('/posts/invariants', desc, content), blog, sean, NOW.isoformat())
        assert validate_item(post) == []
        assert post['body'] == '' and post['blocks'] == []
        assert 'image' not in post and 'media' not in post['blogger']
        assert post['url'] == 'https://www.seangoedecke.com/posts/invariants'
        assert post['summary'].startswith('Large systems fail in subtle ways')
        assert len(post['summary']) <= 200 and post['summary'].endswith('…')
        assert 'Caption must be stripped' not in post['summary']
        assert 'WP caption stripped' not in post['summary']
        assert 'alert(1)' not in post['summary']
        assert post['lang'] == 'en'

        # Verify downstream translate_preview + site_item public publication contract
        tr = translate_preview(post, 'feed_summary')
        tr['translated'] = True
        tr['translation'] = {
            'title': '大型系统不变量漂移分析',
            'summary': '当运维不变量偏离代码假设时，大型系统会以隐蔽方式失效。',
            'engine': 'fixture',
            'label': '机器翻译',
        }
        public = site_item(tr)
        assert public is not None
        assert public['body'] == '' and public['blocks'] == []
        assert 'image' not in public and 'media' not in public['blogger']


def test_sean_goedecke_atom_missing_summary_falls_back_to_content():
    blog = _platform('blog')
    sean = _account('blog', 'sean-goedecke')
    atom = f'''<feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>tag:seangoedecke.com,2026:1</id>
        <title>Atom Essay</title>
        <updated>{NOW.isoformat()}</updated>
        <link rel="alternate" href="/posts/atom-essay"/>
        <content type="html">&lt;p&gt;First paragraph of an Atom entry without summary.&lt;/p&gt;&lt;figure&gt;&lt;img src="https://example.org/a.jpg"/&gt;&lt;figcaption&gt;Hidden caption&lt;/figcaption&gt;&lt;/figure&gt;</content>
      </entry>
    </feed>'''
    [post] = feed_posts(atom, blog, sean, NOW.isoformat())
    assert post['summary'] == 'First paragraph of an Atom entry without summary.'
    assert post['body'] == '' and post['blocks'] == []
    assert 'Hidden caption' not in post['summary']


def test_sean_goedecke_prefers_non_empty_summary_and_handles_empty_html():
    blog = _platform('blog')
    sean = _account('blog', 'sean-goedecke')
    # Non-empty description takes strict priority over content:encoded
    [with_desc] = feed_posts(
        _rss_xml('/posts/a', '<p>Author provided summary.</p>', '<p>Full body must not override summary.</p>'),
        blog, sean, NOW.isoformat(),
    )
    assert with_desc['summary'] == 'Author provided summary.'
    assert with_desc['body'] == '' and with_desc['blocks'] == []

    # Both description and content:encoded empty (or media-only) -> stays empty, never fabricates
    for html in (None, '', '<figure><img src="https://example.org/x.jpg"/><figcaption>Only cap</figcaption></figure>'):
        [empty_post] = feed_posts(_rss_xml('/posts/b', '', html), blog, sean, NOW.isoformat())
        assert empty_post['summary'] == '' and empty_post['body'] == '' and empty_post['blocks'] == []


@pytest.mark.parametrize('handle', ['prusa-blog', 'biaodianfu', 'codingnow', '1q43', 'phodal'])
def test_other_feed_summary_blogs_never_fallback_to_html(handle):
    """Allowlist red-team check: only sean-goedecke falls back; all other feed_summary blogs keep zero fallback."""
    blog = _platform('blog')
    acc = _account('blog', handle)
    assert acc['preview_policy'] == 'feed_summary'
    [post] = feed_posts(
        _rss_xml('https://example.org/post', '', '<p>Paid or full body must never leak into summary.</p>'),
        blog, acc, NOW.isoformat(),
    )
    assert post['summary'] == '' and post['body'] == '' and post['blocks'] == []


def test_toodaylab_native_chinese_policy_untouched():
    """Verify toodaylab keeps native_chinese preview policy (summary excerpt only, no body/blocks)."""
    blog = _platform('blog')
    acc = _account('blog', 'toodaylab')
    assert acc['preview_policy'] == 'native_chinese'
    [post] = feed_posts(
        _rss_xml('https://www.toodaylab.com/posts/1', '原生中文摘要。', '<p>完整中文正文不应直接公开。</p>', title='中文标题'),
        blog, acc, NOW.isoformat(),
    )
    assert post['summary'] == '原生中文摘要。' and post['body'] == '' and post['blocks'] == []
