"""PR-851-A 离线合成单测：微博 RSSHub 兜底与 resolve-uid、公众号 resolve-book、即刻镜像清理与 resolve。

全部采用合成/mock 数据，不联网、不读 ~/.config/rebang/*、不碰 tg.db 或 .env。
"""
import io
import json
import os
from datetime import datetime
from pathlib import Path
from PIL import Image
import pytest

from rebang import private_file
from rebang.bloggers import jike as jike_mod
from rebang.bloggers import run as runmod
from rebang.bloggers import weibo as weibo_mod
from rebang.bloggers import weread as weread_mod
from rebang.bloggers.feed import FeedError
from rebang.contract.schema import load_bloggers, validate_item, validate_items_envelope
from rebang.site.health import build_health
from rebang.translate import Cache, Translator

NOW = datetime.fromisoformat('2026-12-20T02:00:00+08:00')
LATER = datetime.fromisoformat('2026-12-20T03:00:00+08:00')
FAKE_COOKIE = 'SUB=SYNTHETIC-TEST-SUB-TOKEN; SUBP=SYNTHETIC-SUBP'

WEIBO_RSSHUB_XML = b'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>\xe9\x98\x91\xe5\xa4\x95\xe7\x9a\x84\xe5\xbe\xae\xe5\x8d\x9a</title>
    <link>https://weibo.com/1560906700</link>
    <image><url>https://tvax1.sinaimg.cn/crop.0.0.100.100/avatar.jpg?Expires=999</url></image>
    <item>
      <title>\xe5\x90\x88\xe6\x88\x90\xe6\x96\xb0\xe5\xb8\x96</title>
      <description><![CDATA[\xe6\x96\xb0\xe6\x8a\x93\xe5\x88\xb0\xe7\x9a\x84\xe5\xbe\xae\xe5\x8d\x9a\xe6\xad\xa3\xe6\x96\x87[\xe7\xac\x91cry]<br><img src="https://tvax1.sinaimg.cn/mw2000/testimg1.jpg" referrerpolicy="no-referrer"><blockquote> - \xe8\xbd\xac\xe5\x8f\x91 <a href="https://weibo.com/1131130415">@\xe5\x8e\x9f\xe5\x8d\x9a\xe4\xb8\xbb</a>:\xe2\x80\x82\xe8\xa2\xab\xe8\xbd\xac\xe5\x8f\x91\xe7\x9a\x84\xe5\x8e\x9f\xe5\xb8\x96\xe5\x86\x85\xe5\xae\xb9<br><img src="https://tvax2.sinaimg.cn/mw2000/quoteimg1.jpg"></blockquote>]]></description>
      <pubDate>Sun, 20 Dec 2026 02:30:00 +0800</pubDate>
      <guid>https://weibo.com/1560906700/RwNewPost1</guid>
      <link>https://weibo.com/1560906700/RwNewPost1</link>
    </item>
    <item>
      <title>\xe5\x90\x8cURL\xe6\x97\xa7\xe5\xb8\x96</title>
      <description><![CDATA[\xe6\x97\xa7\xe5\xb8\x96RSSHub\xe7\x89\x88]]></description>
      <pubDate>Sun, 20 Dec 2026 01:00:00 +0800</pubDate>
      <guid>https://weibo.com/1560906700/RwExisting1</guid>
      <link>https://weibo.com/1560906700/RwExisting1</link>
    </item>
  </channel>
</rss>'''

JIKE_RSSHUB_XML = b'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>\xe4\xb8\x80\xe6\xb3\xbdEze\xe7\x9a\x84\xe5\x8d\xb3\xe5\x88\xbb\xe5\x8a\xa8\xe6\x80\x81</title>
    <link>https://m.okjike.com/users/541e16ce-7faa-4476-ba8a-6b6c8971c75b</link>
    <item>
      <title>\xe5\x8f\x91\xe5\xb8\x83\xe4\xba\x86: \xe6\x9c\x80\xe6\x96\xb0\xe4\xb8\x80\xe6\x9d\xa1</title>
      <description>\xe6\x9c\x80\xe6\x96\xb0\xe4\xb8\x80\xe6\x9d\xa1\xe6\xad\xa3\xe6\x96\x87</description>
      <pubDate>Fri, 18 Dec 2026 09:09:35 GMT</pubDate>
      <guid>https://m.okjike.com/originalPosts/111</guid>
      <link>https://m.okjike.com/originalPosts/111</link>
    </item>
    <item>
      <title>\xe5\x8f\x91\xe5\xb8\x83\xe4\xba\x86: \xe8\xbe\x83\xe6\x97\xa9\xe4\xb8\x80\xe6\x9d\xa1</title>
      <description>\xe8\xbe\x83\xe6\x97\xa9\xe4\xb8\x80\xe6\x9d\xa1\xe6\xad\xa3\xe6\x96\x87</description>
      <pubDate>Thu, 17 Dec 2026 08:00:00 GMT</pubDate>
      <guid>https://m.okjike.com/originalPosts/110</guid>
      <link>https://m.okjike.com/originalPosts/110</link>
    </item>
  </channel>
</rss>'''


def _platform(pid):
    return next(p for p in load_bloggers()['platforms'] if p['id'] == pid)


def _tiny_png_bytes():
    buf = io.BytesIO()
    Image.new('RGB', (16, 16), (120, 180, 220)).save(buf, format='PNG')
    return buf.getvalue()


def _make_cookie_file(tmp_path):
    cfg = tmp_path / 'priv'
    cfg.mkdir(mode=0o700, exist_ok=True)
    os.chmod(cfg, 0o700)
    cookie = cfg / 'weibo-cookie.txt'
    cookie.write_text(FAKE_COOKIE + '\n', encoding='utf-8')
    os.chmod(cookie, 0o600)
    return cookie


def _weibo_opts(tmp_path, get_fn, *, localize=False, media_get=None, rsshub=None):
    cookie = _make_cookie_file(tmp_path)
    o = runmod.Options(
        weibo_cookie_file=str(cookie),
        weibo_output=str(tmp_path / 'wb-out'),
        pause=0,
        translator=Translator(engine='cache', cache=Cache(tmp_path / 'tcache.json')),
    )
    o.weibo_get = get_fn
    o.localize_media = localize
    if localize:
        o.media_dir = tmp_path / 'media'
        if media_get is not None:
            o.weibo_media_get = media_get
    if rsshub is not None:
        o.weibo_rsshub = rsshub
    return o


# ---------- 1. 微博 RSSHub 兜底 ----------

def test_weibo_rsshub_default_mirrors_prioritize_ktachibana_and_cups():
    roots = weibo_mod.rsshub_roots()
    assert roots == ['https://rsshub.ktachibana.party', 'https://rsshub.cups.moe']


def test_weibo_fetch_rsshub_account_handles_timeout_and_non_xml():
    calls = []
    acc = {'handle': '1560906700', 'name': '阑夕'}

    def http(url):
        calls.append(url)
        if 'ktachibana' in url:
            raise TimeoutError('read timed out')
        if 'cups' in url:
            return b'<html><body>429 Too Many Requests</body></html>'
        return WEIBO_RSSHUB_XML

    roots = ['https://rsshub.ktachibana.party', 'https://rsshub.cups.moe', 'https://rsshub.backup.example']
    body, used = weibo_mod.fetch_rsshub_account(http, roots, acc, start=0)
    assert used == 'https://rsshub.backup.example'
    assert body == WEIBO_RSSHUB_XML
    assert len(calls) == 3
    assert all('/weibo/user/1560906700' in u for u in calls)


def test_weibo_login_expired_falls_back_to_rsshub_keeps_login_expired_and_localizes_media(tmp_path, capsys):
    # 第一轮：模拟上次 Cookie 正常拿到的富数据（含热评与互动数）
    def good_cookie_get(url, cookie):
        assert cookie == FAKE_COOKIE
        if '/ajax/statuses/mymblog?' in url:
            return {
                'ok': 1,
                'data': {
                    'list': [{
                        'idstr': '9990001',
                        'mblogid': 'RwExisting1',
                        'created_at': 'Sun Dec 20 01:00:00 +0800 2026',
                        'text_raw': '旧帖完整 Cookie 版',
                        'attitudes_count': 88,
                        'comments_count': 12,
                        'reposts_count': 5,
                        'user': {'idstr': '1560906700', 'screen_name': '阑夕'},
                    }]
                },
            }
        if '/ajax/statuses/buildComments?' in url:
            return {'ok': 1, 'data': [{'idstr': '1', 'text_raw': '热评一条', 'like_counts': 9, 'user': {'idstr': '42', 'screen_name': '路人'}}]}
        return {'ok': 1, 'data': {}}

    good = runmod.run(('weibo',), http=lambda u: (_ for _ in ()).throw(AssertionError(u)), now=NOW,
                      opts=_weibo_opts(tmp_path, good_cookie_get), sleep=lambda _: None)
    assert validate_items_envelope(good) == []

    # 第二轮：Cookie 失效 → 首次请求抛 login_expired，后续不再发 Cookie 请求；走 RSSHub 兜底（第 1 镜像非 XML，自动切第 2 镜像）
    cookie_calls = []
    rss_calls = []
    media_calls = []
    png = _tiny_png_bytes()

    def expired_get(url, cookie):
        cookie_calls.append(url)
        raise weibo_mod.WeiboError('login_expired')

    def rsshub_http(url):
        rss_calls.append(url)
        if url.startswith('https://rsshub.ktachibana.party'):
            return b'<html><body>rate limited</body></html>'
        return WEIBO_RSSHUB_XML

    def fake_media_get(url):
        media_calls.append(url)
        return png

    env = runmod.run(
        ('weibo',),
        http=rsshub_http,
        now=LATER,
        previous=good,
        opts=_weibo_opts(tmp_path, expired_get, localize=True, media_get=fake_media_get),
        sleep=lambda _: None,
    )
    assert validate_items_envelope(env) == []
    # Cookie 请求仅触发 1 次，绝不继续用失效 Cookie 扫其余号
    assert len(cookie_calls) == 1
    assert rss_calls and all('SUB=' not in u and 'SYNTHETIC' not in u for u in rss_calls)

    wb = next(p for p in env['platforms'] if p['id'] == 'weibo')
    # 严禁伪装成 ok：平台与所有账号必须保持 login_expired，且 last_ok_at 停在上次成功时间
    assert wb['status'] == 'login_expired'
    assert 'Cookie 已失效' in wb['reason'] and 'RSSHub' in wb['reason']
    assert wb['last_ok_at'] == good['generated_at']
    assert {a['status'] for a in wb['accounts']} == {'login_expired'}
    assert {a['error'] for a in wb['accounts']} == {'weibo_cookie_expired'}
    assert all(a['fallback'] == 'rsshub' and a['via'] == 'rsshub.cups.moe' for a in wb['accounts'])
    assert all('RSSHub' in a['reason'] for a in wb['accounts'])
    assert all(a['last_ok_at'] == good['generated_at'] for a in wb['accounts'])

    # build_health 投影结果也必须严格保持 login_expired（绝不伪装 ok）
    health = build_health([('bloggers.json', env)], env['items'], LATER)
    hwb = next(s for s in health['sources'] if s['id'] == 'weibo')
    assert hwb['status'] == 'login_expired'
    assert hwb['issue_since'] == good['generated_at']
    assert all(a['status'] == 'login_expired' for a in hwb['accounts'])

    # 合并结果：新帖（RwNewPost1）入库 + 同 URL 旧帖保留原 Cookie 富数据（metrics + comments）
    lanxi_items = [i for i in env['items'] if i['source_id'] == 'weibo-1560906700']
    assert len(lanxi_items) == 2
    by_url = {i['url']: i for i in lanxi_items}
    new_post = by_url['https://weibo.com/1560906700/RwNewPost1']
    old_post = by_url['https://weibo.com/1560906700/RwExisting1']
    assert '😂' in new_post['body']
    assert new_post['blogger']['quote']['display_name'] == '原博主'
    assert new_post['blogger']['quote']['media'][0]['local']['rel'].startswith('weibo/')
    assert new_post['blogger']['media'][0]['local']['rel'].startswith('weibo/')
    assert new_post['image_local']['rel'].startswith('weibo/')
    assert old_post['blogger']['metrics']['like'] == 88
    assert old_post['blogger']['comments'][0]['text'] == '热评一条'
    assert any('testimg1.jpg' in u for u in media_calls)

    # 输出与日志绝不泄露 Cookie
    out_blob = json.dumps(env, ensure_ascii=False) + ''.join(capsys.readouterr())
    assert 'SYNTHETIC-TEST-SUB' not in out_blob


def test_weibo_login_expired_all_rsshub_mirrors_fail_keeps_previous_stale(tmp_path):
    def good_get(url, cookie):
        if '/ajax/statuses/mymblog?' in url:
            return {
                'ok': 1,
                'data': {'list': [{
                    'idstr': '7001', 'mblogid': 'RwOld1',
                    'created_at': 'Sun Dec 20 01:00:00 +0800 2026',
                    'text_raw': '旧帖保留',
                    'user': {'idstr': '1560906700', 'screen_name': '阑夕'},
                }]},
            }
        return {'ok': 1, 'data': {}}

    good = runmod.run(('weibo',), http=lambda u: (_ for _ in ()).throw(AssertionError(u)), now=NOW,
                      opts=_weibo_opts(tmp_path, good_get), sleep=lambda _: None)

    def expired_get(url, cookie):
        raise weibo_mod.WeiboError('login_expired')

    def all_down(url):
        raise FeedError('timeout')

    env = runmod.run(('weibo',), http=all_down, now=LATER, previous=good,
                     opts=_weibo_opts(tmp_path, expired_get), sleep=lambda _: None)
    wb = next(p for p in env['platforms'] if p['id'] == 'weibo')
    assert wb['status'] == 'login_expired'
    assert all(a.get('stale') and 'fallback' not in a for a in wb['accounts'])
    assert len([i for i in env['items'] if i['blogger']['platform'] == 'weibo']) == len(wb['accounts'])


# ---------- 2. 微博免登访客 resolve-uid ----------

@pytest.mark.parametrize('url,expected', [
    ('https://weibo.com/u/1560906700', ('uid', '1560906700')),
    ('https://m.weibo.cn/u/1560906700?from=test', ('uid', '1560906700')),
    ('https://weibo.com/profile/1560906700', ('uid', '1560906700')),
    ('https://weibo.com/1560906700', ('uid', '1560906700')),
    ('https://weibo.com/linfcstmr', ('custom', 'linfcstmr')),
    ('https://www.weibo.com/linfcstmr/', ('custom', 'linfcstmr')),
])
def test_weibo_parse_profile_url_valid(url, expected):
    assert weibo_mod.parse_profile_url(url) == expected


@pytest.mark.parametrize('bad_url', [
    'https://example.com/u/1560906700',
    'https://user:pass@weibo.com/u/1560906700',
    'https://weibo.com/login',
    'https://weibo.com/ajax/statuses/mymblog',
    'https://weibo.com/',
    'javascript:alert(1)',
    'https://weibo.com/u/1560906700\nnewline',
])
def test_weibo_parse_profile_url_rejects_bad_inputs(bad_url):
    with pytest.raises(weibo_mod.WeiboError):
        weibo_mod.parse_profile_url(bad_url)


def test_weibo_resolve_uid_custom_and_numeric_never_touch_local_cookie(monkeypatch, capsys):
    # 严禁触碰本地凭据文件读写
    monkeypatch.setattr(private_file, 'read_private', lambda *a, **k: pytest.fail('must not read local private file'))
    monkeypatch.setattr(private_file, 'write_private', lambda *a, **k: pytest.fail('must not write local private file'))
    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: pytest.fail('must not inspect local cookie path'))

    seen_urls = []

    def fake_visitor(timeout=15):
        return 'SUB=GUEST-ONLY-TOKEN; SUBP=GUEST-SUBP'

    def fake_profile(url, cookie, timeout=15):
        seen_urls.append(url)
        assert cookie == 'SUB=GUEST-ONLY-TOKEN; SUBP=GUEST-SUBP'
        if 'custom=linfcstmr' in url:
            return {'ok': 1, 'data': {'user': {'idstr': '2169039837', 'screen_name': 'karminski-牙医'}}}
        if 'uid=1560906700' in url:
            return {'ok': 1, 'data': {'user': {'idstr': '1560906700', 'screen_name': '阑夕'}}}
        return {'ok': 1, 'data': {}}

    monkeypatch.setattr(weibo_mod, 'fetch_visitor_cookie', fake_visitor)
    monkeypatch.setattr(weibo_mod, 'http_json', fake_profile)

    rc = weibo_mod.main(['resolve-uid', 'https://weibo.com/linfcstmr'])
    assert rc == 0
    out1 = capsys.readouterr().out
    assert 'GUEST-ONLY-TOKEN' not in out1 and 'SUB=' not in out1
    data1 = json.loads(out1)
    assert data1['ok'] is True and data1['uid'] == '2169039837' and data1['name'] == 'karminski-牙医'
    assert data1['bloggers_entry'] == {
        'handle': 'linfcstmr', 'uid': '2169039837', 'name': 'karminski-牙医', 'home': 'https://weibo.com/linfcstmr',
    }

    rc2 = weibo_mod.main(['resolve-uid', 'https://m.weibo.cn/u/1560906700'])
    assert rc2 == 0
    data2 = json.loads(capsys.readouterr().out)
    assert data2['ok'] is True and data2['uid'] == '1560906700'
    assert data2['bloggers_entry'] == {
        'handle': '1560906700', 'name': '阑夕', 'home': 'https://weibo.com/u/1560906700',
    }
    assert any('custom=linfcstmr' in u for u in seen_urls)
    assert any('uid=1560906700' in u for u in seen_urls)


def test_weibo_fetch_visitor_cookie_falls_back_to_genvisitor1_incarnate(monkeypatch):
    def fake_post(url, form, timeout=15, opener=None):
        if 'genvisitor2' in url:
            return 'window.visitor_gray_callback({"retcode":50000000,"msg":"retry"});'
        return 'window.gen_callback({"retcode":20000000,"data":{"tid":"TID_SYNTH_1"}});'

    def fake_get(url, timeout=15, opener=None):
        assert 'a=incarnate' in url and 'TID_SYNTH_1' in url
        return 'window.cross_domain({"retcode":20000000,"data":{"sub":"_2AkGuestSub","subp":"0033GuestSubp"}});'

    monkeypatch.setattr(weibo_mod, '_visitor_post', fake_post)
    monkeypatch.setattr(weibo_mod, '_visitor_get', fake_get)
    cookie = weibo_mod.fetch_visitor_cookie()
    assert cookie == 'SUB=_2AkGuestSub; SUBP=0033GuestSubp'


# ---------- 3. 公众号免登 resolve-book ----------

def test_weread_resolve_book_parses_var_biz_and_never_touches_session(monkeypatch, capsys):
    monkeypatch.setattr(private_file, 'read_private', lambda *a, **k: pytest.fail('must not read local session'))
    monkeypatch.setattr(weread_mod, 'load_session', lambda *a, **k: pytest.fail('must not load local session'))

    html = '''<!doctype html><html><head><script>
      var biz = "" || "MzIwNzc2NTk0NQ==";
      var nickname = htmlDecode("夕小瑶科技说");
    </script></head><body>ok</body></html>'''
    monkeypatch.setattr(weread_mod, 'fetch_public_mp_article', lambda url, timeout=20: html)

    rc = weread_mod.main(['resolve-book', 'https://mp.weixin.qq.com/s/SyntheticShortToken'])
    assert rc == 0
    out = capsys.readouterr().out
    assert 'skey' not in out and 'wr_rt' not in out
    data = json.loads(out)
    assert data['ok'] is True
    assert data['biz'] == 'MzIwNzc2NTk0NQ=='
    assert data['biz_id'] == '3207765945'
    assert data['book_id'] == 'MP_WXS_3207765945'
    assert data['name'] == '夕小瑶科技说'
    assert data['bloggers_entry'] == {
        'handle': '夕小瑶科技说', 'name': '夕小瑶科技说', 'book_id': 'MP_WXS_3207765945',
    }


def test_weread_resolve_book_falls_back_to_url_biz_when_html_lacks_var_biz():
    res = weread_mod.resolve_book_from_article(
        'https://mp.weixin.qq.com/s?__biz=MzY5ODQwMTkxNA==&mid=2247&idx=1',
        fetch_html=lambda url: '<html><body><strong class="profile_nickname">Founder Park</strong></body></html>',
    )
    assert res['book_id'] == 'MP_WXS_3698401914'
    assert res['name'] == 'Founder Park'


@pytest.mark.parametrize('bad_url', [
    'http://mp.weixin.qq.com/s/abc',
    'https://evil.example/s?__biz=MzIwNzc2NTk0NQ==',
    'https://mp.weixin.qq.com/other/path',
    'https://user:pass@mp.weixin.qq.com/s/abc',
    'https://mp.weixin.qq.com/s/abc\nfoo',
])
def test_weread_resolve_book_rejects_unsafe_urls(bad_url):
    with pytest.raises(weread_mod.WereadError) as exc:
        weread_mod.resolve_book_from_article(bad_url, fetch_html=lambda u: pytest.fail('must not fetch bad url'))
    assert exc.value.code == 'bad_url'


@pytest.mark.parametrize('bad_biz', ['not-base64!!!', 'YWJjZGVm', 'MTIz'])
def test_weread_decode_biz_rejects_non_numeric_or_invalid_base64(bad_biz):
    with pytest.raises(weread_mod.WereadError) as exc:
        weread_mod.decode_biz_to_book_id(bad_biz)
    assert exc.value.code == 'invalid_biz'


# ---------- 4. 即刻默认镜像清理与 resolve ----------

def test_jike_default_mirrors_exclude_liumingye():
    assert all('rsshub.liumingye.cn' not in m for m in jike_mod.DEFAULT_MIRRORS)
    roots = jike_mod.roots_of(None, _platform('jike'))
    assert roots == [
        'https://rsshub.ktachibana.party',
        'https://rsshub.cups.moe',
        'https://rsshub.rssforever.com',
    ]
    # 显式传入 --jike-rsshub 时保留调用方指定值
    explicit = jike_mod.roots_of('https://rsshub.liumingye.cn,https://rsshub.cups.moe', _platform('jike'))
    assert explicit == ['https://rsshub.liumingye.cn', 'https://rsshub.cups.moe']


def test_jike_resolve_follows_shortlink_and_verifies_via_mirror_pool(monkeypatch, capsys):
    hops = []
    rss_calls = []

    def fake_hop(url):
        hops.append(url)
        if url == 'https://okjk.co/ShortShare1':
            return 302, 'https://m.okjike.com/users/541e16ce-7faa-4476-ba8a-6b6c8971c75b?s=abc', b''
        raise AssertionError(f'unexpected hop {url}')

    def fake_http(url):
        rss_calls.append(url)
        if 'ktachibana' in url:
            return b'<html>error</html>'  # 第一个镜像回非 XML，自动切下一个
        return JIKE_RSSHUB_XML

    res = jike_mod.resolve_user('https://okjk.co/ShortShare1', fetch_hop=fake_hop, http=fake_http)
    assert res['ok'] is True
    assert res['uuid'] == '541e16ce-7faa-4476-ba8a-6b6c8971c75b'
    assert res['name'] == '一泽Eze'
    assert res['count'] == 2
    assert res['latest_published_at'] == '2026-12-18T17:09:35+08:00'
    assert res['via'] == 'rsshub.cups.moe'
    assert res['bloggers_entry'] == {'handle': '541e16ce-7faa-4476-ba8a-6b6c8971c75b', 'name': '一泽Eze'}
    assert all('liumingye' not in u for u in rss_calls)

    # CLI 入口（直链免跳转）
    monkeypatch.setattr(jike_mod, '_default_rsshub_http', lambda timeout=15: fake_http)
    rc = jike_mod.main(['resolve', 'https://web.okjike.com/u/541e16ce-7faa-4476-ba8a-6b6c8971c75b'])
    assert rc == 0
    cli_data = json.loads(capsys.readouterr().out)
    assert cli_data['uuid'] == '541e16ce-7faa-4476-ba8a-6b6c8971c75b' and cli_data['count'] == 2


def test_jike_resolve_extracts_uuid_from_post_html_and_blocks_off_domain_redirect():
    uuid, resolved = jike_mod.resolve_uuid(
        'https://m.okjike.com/originalPosts/68cec2a73ea7571a78e4ab7d',
        fetch_hop=lambda u: (200, '', b'<html><a href="https://m.okjike.com/users/46CC5501-7267-4021-81CC-694FD6C69FB0">u</a></html>'),
    )
    assert uuid == '46CC5501-7267-4021-81CC-694FD6C69FB0'
    assert resolved.startswith('https://m.okjike.com/originalPosts/')

    with pytest.raises(FeedError) as exc:
        jike_mod.resolve_uuid(
            'https://okjk.co/EvilRedirect',
            fetch_hop=lambda u: (302, 'https://169.254.169.254/latest/meta-data/', b''),
        )
    assert exc.value.code == 'unsupported_host'

    with pytest.raises(FeedError) as exc2:
        jike_mod.resolve_uuid('https://evil.example/users/541e16ce-7faa-4476-ba8a-6b6c8971c75b')
    assert exc2.value.code == 'unsupported_host'


# ---------- 5. R1 阻断回归与红队单测 ----------

def test_weibo_rsshub_fallback_then_cookie_recovery_dedups_by_url_and_preserves_history(tmp_path):
    """阻断 1 回归：先 Cookie → 再 RSSHub 降级抓到新帖（mblogid）→ 再 Cookie 恢复抓到同帖（数字 idstr），
    不产生双份重复、优先保留 Cookie 富数据（metrics/comments），且不挤掉仍在 limit 内的老帖。"""
    t1 = datetime.fromisoformat('2026-12-20T01:00:00+08:00')
    t2 = datetime.fromisoformat('2026-12-20T02:00:00+08:00')
    t3 = datetime.fromisoformat('2026-12-20T03:00:00+08:00')

    # Round 1: Cookie 正常，入库 2 条老帖（limit=3）
    def round1_get(url, cookie):
        if '/ajax/statuses/mymblog?' in url:
            return {'ok': 1, 'data': {'list': [
                {'idstr': '1002', 'mblogid': 'RwOlder2', 'created_at': 'Sun Dec 20 00:30:00 +0800 2026',
                 'text_raw': '老帖2', 'user': {'idstr': '1560906700', 'screen_name': '阑夕'}},
                {'idstr': '1001', 'mblogid': 'RwOlder1', 'created_at': 'Sun Dec 20 00:10:00 +0800 2026',
                 'text_raw': '老帖1', 'user': {'idstr': '1560906700', 'screen_name': '阑夕'}},
            ]}}
        return {'ok': 1, 'data': {}}

    o1 = _weibo_opts(tmp_path, round1_get)
    o1.limit = 3
    env1 = runmod.run(('weibo',), http=lambda u: (_ for _ in ()).throw(AssertionError(u)), now=t1, opts=o1, sleep=lambda _: None)

    # Round 2: Cookie 失效 → RSSHub 降级抓到新帖 RwBridge1（id 用 mblogid，URL 带追踪 query 与 http）
    bridge_xml = b'''<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>lanxi</title>
      <item>
        <title>bridge</title>
        <description><![CDATA[\xe9\x99\x8d\xe7\xba\xa7\xe6\x9c\x9f\xe6\x8a\x93\xe5\x88\xb0\xe7\x9a\x84\xe6\x96\xb0\xe5\xb8\x96]]></description>
        <pubDate>Sun, 20 Dec 2026 01:45:00 +0800</pubDate>
        <guid>https://weibo.com/1560906700/RwBridge1</guid>
        <link>http://www.weibo.com/1560906700/RwBridge1/?from=rss</link>
      </item>
    </channel></rss>'''

    def round2_expired(url, cookie):
        raise weibo_mod.WeiboError('login_expired')

    o2 = _weibo_opts(tmp_path, round2_expired)
    o2.limit = 3
    env2 = runmod.run(('weibo',), http=lambda u: bridge_xml, now=t2, previous=env1, opts=o2, sleep=lambda _: None)
    lanxi2 = [i for i in env2['items'] if i['source_id'] == 'weibo-1560906700']
    assert [i['id'] for i in lanxi2] == [
        'weibo-1560906700:RwBridge1',
        'weibo-1560906700:1002',
        'weibo-1560906700:1001',
    ]

    # Round 3: Cookie 恢复！mymblog 返回同帖 RwBridge1（数字 idstr=9999001，带热评与互动数）
    def round3_recovered(url, cookie):
        if '/ajax/statuses/mymblog?' in url:
            return {'ok': 1, 'data': {'list': [
                {'idstr': '9999001', 'mblogid': 'RwBridge1', 'created_at': 'Sun Dec 20 01:45:00 +0800 2026',
                 'text_raw': '恢复后的完整富数据正文', 'attitudes_count': 123, 'comments_count': 9, 'reposts_count': 4,
                 'user': {'idstr': '1560906700', 'screen_name': '阑夕'}},
            ]}}
        if '/ajax/statuses/buildComments?' in url:
            return {'ok': 1, 'data': [
                {'idstr': 'c1', 'text_raw': '恢复后的热评', 'like_counts': 50,
                 'user': {'idstr': '77', 'screen_name': '评论者'}},
            ]}
        return {'ok': 1, 'data': {}}

    o3 = _weibo_opts(tmp_path, round3_recovered)
    o3.limit = 3
    env3 = runmod.run(('weibo',), http=lambda u: (_ for _ in ()).throw(AssertionError(u)), now=t3, previous=env2, opts=o3, sleep=lambda _: None)
    assert validate_items_envelope(env3) == []
    lanxi3 = [i for i in env3['items'] if i['source_id'] == 'weibo-1560906700']
    # 严格 3 条：RwBridge1 替换为 Cookie 富数据版，老帖 1002 和 1001 完整保留无挤出、无重复
    assert [i['id'] for i in lanxi3] == [
        'weibo-1560906700:9999001',
        'weibo-1560906700:1002',
        'weibo-1560906700:1001',
    ]
    assert lanxi3[0]['body'] == '恢复后的完整富数据正文'
    assert lanxi3[0]['blogger']['metrics']['like'] == 123
    assert lanxi3[0]['blogger']['comments'][0]['text'] == '恢复后的热评'


def test_rsshub_roots_validate_with_safe_http_url_in_weibo_and_jike():
    bad_inputs = ','.join([
        'https://user:pass@rsshub.example',
        'https://rsshub.example/has space',
        'ftp://rsshub.example',
        'javascript:alert(1)',
        'https://rsshub.example/?query=1',
        'https://rsshub.example/#frag',
        'https://rsshub.example:0',
        'https://rsshub.ktachibana.party/',
        'http://127.0.0.1:1200/',
    ])
    assert weibo_mod.rsshub_roots(bad_inputs) == ['https://rsshub.ktachibana.party', 'http://127.0.0.1:1200']
    assert jike_mod.roots_of(bad_inputs) == ['https://rsshub.ktachibana.party', 'http://127.0.0.1:1200']


def test_default_rsshub_http_blocks_cross_origin_and_internal_redirects():
    import urllib.error

    # 验证禁重定向 handler 本身绝不跟随任何 3xx
    assert weibo_mod._NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'http://169.254.169.254/') is None
    assert jike_mod._NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'http://169.254.169.254/') is None

    class RedirectOpener:
        def __init__(self, target):
            self.target = target

        def open(self, req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 302, 'Found', {'Location': self.target}, None)

    for target in ('http://169.254.169.254/latest/meta-data/', 'https://evil.example/rss', 'http://127.0.0.1:8080/'):
        wb_fetch = weibo_mod._default_rsshub_http(opener=RedirectOpener(target))
        with pytest.raises(FeedError) as wb_exc:
            wb_fetch('https://rsshub.ktachibana.party/weibo/user/1560906700')
        assert wb_exc.value.code == 'redirect_blocked'

        jk_fetch = jike_mod._default_rsshub_http(opener=RedirectOpener(target))
        with pytest.raises(FeedError) as jk_exc:
            jk_fetch('https://rsshub.ktachibana.party/jike/user/541e16ce-7faa-4476-ba8a-6b6c8971c75b')
        assert jk_exc.value.code == 'redirect_blocked'


def test_weibo_rsshub_media_and_avatar_block_non_weibo_and_internal_urls(tmp_path):
    """阻断 2 红队：第三方 RSSHub XML 注入内网/任意外域/仿冒域名/非 HTTPS/非 443 端口媒体与头像时，
    必须全部拦截，严禁流入 media.localize_weibo。"""
    malicious_xml = b'''<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <title>attacker</title>
      <image><url>https://169.254.169.254/latest/meta-data/avatar.jpg</url></image>
      <item>
        <title>ssrf</title>
        <description><![CDATA[\xe6\xb5\x8b\xe8\xaf\x95\xe6\xad\xa3\xe6\x96\x87
          <img src="https://169.254.169.254/secret.png">
          <img src="https://127.0.0.1/local.jpg">
          <img src="https://evil.example/track.jpg">
          <img src="https://evil-sinaimg.cn/fake.jpg">
          <img src="https://sinaimg.cn.evil.com/fake.jpg">
          <img src="http://tvax1.sinaimg.cn/mw2000/plaintext.jpg">
          <img src="https://tvax1.sinaimg.cn:8443/badport.jpg">
          <img src="https://tvax1.sinaimg.cn/mw2000/allowed_ok.jpg">
          <video src="https://evil.example/v.mp4" poster="https://127.0.0.1/p.jpg"></video>
          <video src="https://f.video.weibocdn.com/o0/allowed_v.mp4" poster="https://wx1.sinaimg.cn/large/allowed_poster.jpg"></video>
          <blockquote> - \xe8\xbd\xac\xe5\x8f\x91 <a href="https://weibo.com/111">@\xe5\x8e\x9f\xe5\x8d\x9a\xe4\xb8\xbb</a>:\xe2\x80\x82\xe5\xbc\x95\xe7\x94\xa8
            <img src="https://evil.example/quote-ssrf.jpg">
            <img src="https://wx2.sinaimg.cn/large/allowed_quote.jpg">
          </blockquote>
        ]]></description>
        <pubDate>Sun, 20 Dec 2026 02:30:00 +0800</pubDate>
        <guid>https://weibo.com/1560906700/RwSsrf1</guid>
        <link>https://weibo.com/1560906700/RwSsrf1</link>
      </item>
    </channel></rss>'''

    items = weibo_mod.rsshub_posts(malicious_xml, _platform('weibo'), {'handle': '1560906700', 'name': '阑夕'}, NOW.isoformat())
    assert len(items) == 1
    assert validate_item(items[0]) == []
    b = items[0]['blogger']
    assert 'avatar' not in b
    assert [m['url'] for m in b['media']] == [
        'https://tvax1.sinaimg.cn/mw2000/allowed_ok.jpg',
        'https://f.video.weibocdn.com/o0/allowed_v.mp4',
    ]
    assert b['media'][1]['preview_url'] == 'https://wx1.sinaimg.cn/large/allowed_poster.jpg'
    assert [m['url'] for m in b['quote']['media']] == ['https://wx2.sinaimg.cn/large/allowed_quote.jpg']

    # 端到端验证 media.localize_weibo 绝对只收到白名单内的微博官方图床 URL
    seen_media = []
    png = _tiny_png_bytes()

    def expired_get(url, cookie):
        raise weibo_mod.WeiboError('login_expired')

    def track_media_get(url):
        seen_media.append(url)
        return png

    env = runmod.run(
        ('weibo',),
        http=lambda u: malicious_xml,
        now=LATER,
        opts=_weibo_opts(tmp_path, expired_get, localize=True, media_get=track_media_get),
        sleep=lambda _: None,
    )
    assert validate_items_envelope(env) == []
    assert seen_media
    assert set(seen_media) == {
        'https://tvax1.sinaimg.cn/mw2000/allowed_ok.jpg',
        'https://wx1.sinaimg.cn/large/allowed_poster.jpg',
        'https://wx2.sinaimg.cn/large/allowed_quote.jpg',
    }

