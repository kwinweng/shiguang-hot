"""X 收件包 v2 可选字段（规格 X-INBOX-V2-SPEC §2/§3/§6）：只用合成数据。"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from rebang.bloggers.common import translate_quote
from rebang.bloggers.run import Options, _backfill_cached_translation, run, write_atomic
from rebang.chinese_news import site_item
from rebang.contract.schema import load_bloggers, validate_item, validate_items_envelope
from rebang.translate import Cache, Translator

NOW = datetime(2026, 12, 1, 3, 50, tzinfo=timezone.utc)
HANDLES = [a['handle'] for p in load_bloggers()['platforms'] if p['id'] == 'x' for a in p['accounts']]
FIXTURE = Path(__file__).parent / 'fixtures' / 'rebang' / 'bloggers' / 'x_inbox_v1'
AVATAR = 'https://pbs.twimg.com/profile_images/1/abc_normal.jpg'
COVER = 'https://pbs.twimg.com/amplify_video_thumb/1/img/cover.jpg'
MP4 = 'https://video.twimg.com/amplify_video/1/vid/avc1/720x720/clip.mp4'


def row(pid='123', handle='karpathy', text='合成正文', images=(), **extra):
    return dict(handle=handle, id=pid, published_at='2026-12-01T01:00:00Z', text=text,
                url=f'https://x.com/{handle}/status/{pid}', image_urls=list(images), **extra)


def collect(tmp_path, *posts):
    inbox = tmp_path / 'inbox'
    inbox.mkdir(exist_ok=True)
    payload = dict(schema_version=1, generated_at='2026-12-01T03:10:00Z', checked_handles=HANDLES,
                   failed_handles=[], posts=list(posts))
    (inbox / 'x-posts-20261201T0300Z.json').write_text(json.dumps(payload), encoding='utf-8')
    envelope = run(('x',), now=NOW, opts=Options(x_inbox=inbox))
    assert validate_items_envelope(envelope) == []
    return envelope


def cards(envelope):
    return {item['id'].rsplit(':', 1)[1]: item for item in envelope['items']}


def status(envelope):
    return {a['handle']: a['status'] for p in envelope['platforms'] for a in p['accounts']}


# ---------- §6.1 只含旧字段：与改动前的 main 逐字节一致 ----------

def test_legacy_only_package_is_byte_identical_to_main(monkeypatch):
    """expected-bloggers.json 由未改动的 origin/main 代码在旧 16 号名单同一固定时钟下生成。"""
    import rebang.bloggers.run as runmod
    base = load_bloggers()
    x16 = next(p for p in base['platforms'] if p['id'] == 'x')
    roster16 = {'platforms': [dict(x16, accounts=list(x16['accounts'][:16]))]}
    monkeypatch.setattr(runmod, 'load_bloggers', lambda: roster16)
    envelope = run(('x',), now=NOW, opts=Options(x_inbox=FIXTURE))
    got = json.dumps(envelope, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
    assert got == (FIXTURE / 'expected-bloggers.json').read_text(encoding='utf-8')
    for item in envelope['items']:
        assert set(item['blogger']) == {'platform', 'handle', 'display_name', 'media', 'quote'}
        assert 'reply_to' not in item['blogger']


# ---------- 新字段的正常映射 ----------

def test_v2_fields_map_onto_blogger(tmp_path):
    envelope = collect(tmp_path, row(
        '700', text='看这个 https://t.co/Ab1 和视频', author={'avatar': AVATAR, 'verified': True},
        metrics={'reply': 1, 'repost': 2, 'like': 3, 'view': 99},
        urls=[{'tco': 'https://t.co/Ab1', 'expanded': 'https://example.com/a?b=1'}],
        media=[{'type': 'video', 'preview_url': COVER, 'url': MP4, 'duration_ms': 1500}],
        quote={'id': '9', 'handle': 'orig_1', 'name': '原作者', 'text': '原帖 https://t.co/zz', 'published_at': '2026-11-30T16:00:00Z'},
        reply_to={'id': '8', 'handle': 'other', 'text': '@karpathy @x 被回复的帖子'}))
    item = cards(envelope)['700']
    b = item['blogger']
    assert item['body'] == '看这个 https://example.com/a?b=1 和视频'
    assert item['url'] == 'https://x.com/karpathy/status/700'
    assert b['avatar'] == 'https://pbs.twimg.com/profile_images/1/abc_400x400.jpg'
    assert b['verified'] is True
    assert b['metrics'] == {'reply': 1, 'repost': 2, 'like': 3}
    assert b['media'] == [{'type': 'video', 'url': MP4, 'preview_url': COVER, 'duration_ms': 1500}]
    assert item['image'] == {'url': COVER}
    assert b['quote'] == {'handle': 'orig_1', 'display_name': '原作者', 'text': '原帖',
                          'url': 'https://x.com/orig_1/status/9', 'published_at': '2026-12-01T00:00:00+08:00'}
    assert b['reply_to'] == {'handle': 'other', 'text': '被回复的帖子', 'url': 'https://x.com/other/status/8'}


# ---------- §6.2 可选字段坏了：只丢这些字段 ----------

@pytest.mark.parametrize('avatar', ['http://pbs.twimg.com/a_normal.jpg', 'https://evil.example/a_normal.jpg',
                                    'https://pbs.twimg.com.evil.example/a.jpg', 'https://u@pbs.twimg.com/a.jpg',
                                    'https://pbs.twimg.com:8443/a.jpg', 'javascript:alert(1)', 7])
def test_bad_optional_fields_drop_only_themselves(tmp_path, capsys, avatar):
    envelope = collect(tmp_path, row(
        '701', author={'avatar': avatar, 'verified': 'yes'},
        metrics={'reply': 2, 'repost': True, 'like': -1},
        quote={'id': '9', 'handle': 'bad-handle!', 'text': '钓鱼', 'url': 'javascript:alert(1)'},
        reply_to={'id': 'abc', 'handle': 'ok'}), row('702', text='旁边的正常帖'))
    item = cards(envelope)['701']
    b = item['blogger']
    assert item['body'] == '合成正文' and item['url'] == 'https://x.com/karpathy/status/701'
    assert 'avatar' not in b and 'verified' not in b and 'reply_to' not in b
    assert b['metrics'] == {'reply': 2}
    assert b['quote'] is None
    assert '702' in cards(envelope) and status(envelope)['karpathy'] == 'ok'
    assert 'dropped 6 invalid optional field(s)' in capsys.readouterr().err


def test_package_quote_url_is_never_used(tmp_path):
    envelope = collect(tmp_path, row('703', quote={'id': '9', 'handle': 'orig', 'text': '原帖',
                                                   'url': 'https://phish.example/orig/status/9'}))
    assert cards(envelope)['703']['blogger']['quote']['url'] == 'https://x.com/orig/status/9'


# ---------- §6.3 孤立代理字符 ----------

def test_lone_surrogate_drops_only_that_field_and_output_writes(tmp_path):
    raw = row('704', quote={'id': '9', 'handle': 'orig', 'text': 'bad \ud800 text'},
              reply_to={'id': '8', 'handle': 'other', 'text': 'bad \ud800 reply'},
              author={'verified': False, 'avatar': AVATAR + '\ud800'})
    envelope = collect(tmp_path, raw)
    b = cards(envelope)['704']['blogger']
    assert b['quote'] is None
    assert b['reply_to'] == {'handle': 'other', 'url': 'https://x.com/other/status/8'}
    assert b['verified'] is False and 'avatar' not in b
    write_atomic(tmp_path / 'out.json', envelope)  # must not raise UnicodeEncodeError
    assert site_item(cards(envelope)['704']) is not None


# ---------- §6.4 视频没封面、正文为空 ----------

def test_coverless_video_with_empty_body_is_skipped_without_key_error(tmp_path):
    envelope = collect(tmp_path,
                       row('705', text='', media=[{'type': 'video', 'url': MP4}]),
                       row('708', text='‍', media=[{'type': 'video', 'preview_url': None, 'url': MP4}]),
                       row('706', text='', media=[{'type': 'gif', 'preview_url': 'https://evil.example/c.jpg'}]),
                       row('707', text='正常帖'))
    assert set(cards(envelope)) == {'707'}
    assert status(envelope)['karpathy'] == 'ok'


# ---------- §6.5 转推 ----------

def test_two_bloggers_repost_same_post_with_their_own_ids(tmp_path):
    original = {'id': '900', 'handle': 'orig', 'name': '原作者', 'text': '被转的原帖'}
    envelope = collect(tmp_path,
                       row('710', 'karpathy', text='RT 不该出现', is_retweet=True, quote=original),
                       row('711', 'simonw', text='', is_retweet=True, quote=original))
    got = cards(envelope)
    for pid in ('710', '711'):
        b = got[pid]['blogger']
        assert got[pid]['body'] == '' and b['quote']['kind'] == 'forward'
        assert b['quote']['url'] == 'https://x.com/orig/status/900'
        assert site_item(got[pid]) is not None


def test_repost_rows_reusing_the_original_id_invalidate_the_package(tmp_path):
    original = {'id': '900', 'handle': 'orig', 'text': '被转的原帖'}
    envelope = collect(tmp_path, row('900', 'karpathy', text='', is_retweet=True, quote=original),
                       row('900', 'simonw', text='', is_retweet=True, quote=original))
    assert envelope['items'] == []
    assert set(status(envelope).values()) == {'error'}


# ---------- §6.6 名单内 A 引用 / 回复名单内 B ----------

def test_quote_and_reply_between_listed_authors_do_not_change_b(tmp_path):
    b_only = collect(tmp_path, row('720', 'simonw', text='B 的原帖'))
    both = collect(tmp_path, row('720', 'simonw', text='B 的原帖'),
                   row('721', 'karpathy', text='A 引用 B', quote={'id': '720', 'handle': 'simonw', 'text': 'B 的原帖'}),
                   row('722', 'karpathy', text='A 回复 B', reply_to={'id': '720', 'handle': 'simonw', 'text': 'B 的原帖'}))
    b_before = [i for i in b_only['items'] if i['source_id'] == 'x-simonw']
    b_after = [i for i in both['items'] if i['source_id'] == 'x-simonw']
    assert b_after == b_before and len(b_after) == 1
    assert 'comments' not in b_after[0]['blogger']


# ---------- §6.7 外文回复摘要未译好 ----------

@pytest.mark.parametrize('target', ['other', 'karpathy'])
def test_foreign_reply_summary_waits_for_translation(tmp_path, target):
    english = 'A synthetic foreign reply summary that needs translation.'
    envelope = collect(tmp_path, row('730', text='中文回复正文', reply_to={'id': '8', 'handle': target, 'text': english}))
    item = cards(envelope)['730']
    cache = Cache(tmp_path / 'cache.json')
    translate_quote(item, Translator('cache', cache))
    assert 'text_zh' not in item['blogger']['reply_to'] and cache.pending  # queued, not published
    published = site_item(item)
    assert published['blogger']['reply_to'] == {'handle': target, 'url': f'https://x.com/{target}/status/8'}
    assert english not in json.dumps(published, ensure_ascii=False)

    cache.put(english, 'en', '已译的回复摘要', 'fixture')
    filled = _backfill_cached_translation(item, cache)
    reply = site_item(filled)['blogger']['reply_to']
    assert reply['text'] == reply['text_zh'] == '已译的回复摘要'


def test_chinese_reply_summary_is_shown_and_contract_holds(tmp_path):
    envelope = collect(tmp_path, row('731', text='好的', reply_to={'id': '8', 'handle': 'other', 'text': '中文原帖摘要'}))
    published = site_item(cards(envelope)['731'])
    assert published['blogger']['reply_to']['text'] == '中文原帖摘要'
    assert validate_item(published) == []


# ---------- §6.8 引用套引用 + t.co/abc 与 t.co/abcd ----------

def test_nested_quote_is_one_level_and_short_links_match_whole(tmp_path):
    envelope = collect(tmp_path, row(
        '740', text='前 https://t.co/abc 中 https://t.co/abcd 后 https://t.co/abcde 尾巴',
        urls=[{'tco': 'https://t.co/abcd', 'expanded': 'https://d.example/'},
              {'tco': 'https://t.co/abc', 'expanded': 'https://c.example/'}],
        quote={'id': '9', 'handle': 'outer', 'text': '外层', 'quote': {'id': '10', 'handle': 'inner', 'text': '内层'}}))
    item = cards(envelope)['740']
    assert item['body'] == '前 https://c.example/ 中 https://d.example/ 后 https://t.co/abcde 尾巴'
    assert set(item['blogger']['quote']) == {'handle', 'display_name', 'text', 'url', 'published_at'}
    assert '内层' not in json.dumps(item, ensure_ascii=False)


# ---------- 自造边界样本 ----------

def test_short_links_absent_from_body_or_unsafe_are_not_used(tmp_path):
    envelope = collect(tmp_path, row(
        '750', text='正文 https://t.co/keep 和 https://t.co/ok 带图尾链 https://t.co/tail', images=['https://pbs.twimg.com/media/a.jpg'],
        urls=[{'tco': 'https://t.co/missing', 'expanded': 'https://m.example/'},
              {'tco': 'https://t.co/keep', 'expanded': 'javascript:alert(1)'},
              {'tco': 'https://t.co/ok', 'expanded': 'http://ok.example/x y'},
              {'tco': 'https://t.co/tail', 'expanded': 'https://x.com/karpathy/status/750/photo/1'},
              'not-an-object']))
    assert cards(envelope)['750']['body'] == '正文 https://t.co/keep 和 https://t.co/ok 带图尾链'


def test_retweet_flag_needs_valid_quote_and_boolean(tmp_path):
    envelope = collect(tmp_path,
                       row('760', text='', is_retweet=True),
                       row('761', text='', is_retweet=True, quote={'id': '9', 'handle': 'orig', 'text': '​'}),
                       row('762', text='不是布尔的转推标记', is_retweet='true'))
    got = cards(envelope)
    assert set(got) == {'762'} and got['762']['blogger']['quote'] is None


def test_gif_and_video_subfields_are_cleaned_individually(tmp_path):
    envelope = collect(tmp_path, row('770', text='', media=[
        {'type': 'gif', 'preview_url': COVER, 'url': 'https://evil.example/x.mp4', 'duration_ms': True},
        {'type': 'video', 'preview_url': COVER, 'url': 'https://video.twimg.com/a/clip.m3u8', 'duration_ms': -5},
        {'type': 'photo', 'preview_url': COVER}]))
    media = cards(envelope)['770']['blogger']['media']
    assert media == [{'type': 'gif', 'url': COVER, 'preview_url': COVER},
                     {'type': 'video', 'url': COVER, 'preview_url': COVER}]


def test_reply_summary_limits_and_mentions(tmp_path):
    envelope = collect(tmp_path,
                       row('780', reply_to={'id': '1', 'handle': 'a', 'text': '长' * 281}),
                       row('781', reply_to={'id': '2', 'handle': 'b', 'text': '@karpathy @c '}),
                       row('782', reply_to={'id': '3', 'handle': 'c', 'text': '短' * 280}),
                       row('783', reply_to={'id': '4', 'handle': 'Abcdefghijklmnop', 'text': '太长账号'}))
    got = cards(envelope)
    assert got['780']['blogger']['reply_to'] == {'handle': 'a', 'url': 'https://x.com/a/status/1'}
    assert 'text' not in got['781']['blogger']['reply_to']
    assert got['782']['blogger']['reply_to']['text'] == '短' * 280
    assert 'reply_to' not in got['783']['blogger']


def test_newer_package_without_quote_does_not_inherit_previous_quote(tmp_path):
    first = collect(tmp_path, row('790', quote={'id': '9', 'handle': 'orig', 'text': '旧引用'},
                                  reply_to={'id': '8', 'handle': 'other', 'text': '旧回复'}))
    path = tmp_path / 'bloggers.json'
    write_atomic(path, first)
    from rebang.bloggers.run import load_previous
    inbox = tmp_path / 'inbox'
    payload = dict(schema_version=1, generated_at='2026-12-01T04:05:00Z', checked_handles=HANDLES,
                   failed_handles=[], posts=[row('790', text='合成正文')])
    (inbox / 'x-posts-20261201T0400Z.json').write_text(json.dumps(payload), encoding='utf-8')
    later = run(('x',), now=datetime(2026, 12, 1, 4, 10, tzinfo=timezone.utc), previous=load_previous(path),
                opts=Options(x_inbox=inbox))
    b = cards(later)['790']['blogger']
    assert b['quote'] is None and 'reply_to' not in b


def test_contract_reply_to_rule(tmp_path):
    item = cards(collect(tmp_path, row('795', reply_to={'id': '8', 'handle': 'other'})))['795']
    assert validate_item(item) == []
    for bad in ({}, {'handle': 'bad handle'}, None, {'handle': 'ok', 'url': 'javascript:x'}, {'handle': 'ok', 'text': 1}):
        broken = dict(item, blogger=dict(item['blogger'], reply_to=bad))
        assert validate_item(broken), bad
