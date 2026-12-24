import json
from datetime import datetime, timedelta, timezone

import pytest

from rebang.bloggers import __main__ as cli
from rebang.bloggers.common import summary_of
from rebang.bloggers.run import Options, load_previous, run, write_atomic
from rebang.contract.schema import load_bloggers, validate_items_envelope
from rebang.site.health import build_health
from rebang.translate import Cache, Translator, text_key

NOW = datetime(2026, 12, 1, 3, 50, tzinfo=timezone.utc)
HANDLES = [a['handle'] for p in load_bloggers()['platforms'] if p['id'] == 'x' for a in p['accounts']]


def post(pid='123', handle='karpathy', text='合成正文'):
    return dict(handle=handle, id=pid, published_at='2026-12-01T01:00:00Z', text=text,
                url=f'https://x.com/{handle}/status/{pid}', image_urls=['https://example.invalid/photo.jpg'])


def package(root, when=NOW, posts=(), failed=(), **changes):
    path = root / when.strftime('x-posts-%Y%m%dT%H00Z.json')
    payload = dict(schema_version=1, generated_at=when.isoformat().replace('+00:00', 'Z'),
                   checked_handles=[h for h in HANDLES if h not in failed], failed_handles=list(failed),
                   posts=list(posts))
    path.write_text(json.dumps(dict(payload, **changes)), encoding='utf-8')
    return path


def collect(root, previous=None, now=NOW):
    return run(('x',), now=now, previous=previous, opts=Options(x_inbox=root))


@pytest.mark.parametrize('reuse', ['same-package', 'same-second', 'expired', 'keep-recent', 'failure'])
def test_retained_posts_read_completed_translations_without_scheduling(tmp_path, monkeypatch, reuse):
    inbox = tmp_path / 'inbox'
    inbox.mkdir()
    raw = [post('123', text='A longer synthetic example. ' * 24),
           post('124', text='Another lengthy synthetic post. ' * 24),
           post('125', text='A synthetic post with no translation.')]
    package(inbox, posts=raw)
    path = tmp_path / 'cache.json'
    cache = Cache(path)
    cache.put(summary_of(raw[0]['text']), 'en', '已有摘要译文', 'fixture-first')
    first = run(('x',), now=NOW, opts=Options(x_inbox=inbox, translator=Translator('cache', cache)))
    by_id = {item['id'].rsplit(':', 1)[1]: item for item in first['items']}
    assert by_id['123']['translation']['summary'] == '已有摘要译文'
    assert by_id['123']['translation']['body_pending'] is True
    assert by_id['124']['translated'] is False
    cache = Cache(path)
    for item in by_id.values():
        assert text_key(item['body']) in cache.pending

    # Legacy comment metadata can be present on a previously published X card.
    by_id['123']['blogger']['comments'] = [
        {'handle': 'reply', 'text': 'A synthetic reply with a translation.'},
        {'handle': 'reply', 'text': 'A synthetic reply without a translation.'},
        {'handle': 'reply', 'text': 'An already translated reply.', 'text_zh': '已有评论译文'},
        {'handle': 'reply', 'text': '中文评论'},
    ]
    previous_path = tmp_path / 'bloggers.json'
    write_atomic(previous_path, first)
    previous = load_previous(previous_path)
    assert previous is not None

    body_zh = '正文译文第一段。\n\n正文译文第二段。' * 20
    for pid in ('123', '124'):
        cache.put(by_id[pid]['body'], 'en', body_zh, 'fixture-body')
    cache.put(by_id['124']['summary'], 'en', '单独缓存的摘要', 'fixture-summary')
    cache.put(by_id['123']['blogger']['comments'][0]['text'], 'en', ' 缓存评论译文 ', 'fixture-reply')
    cache.put(by_id['123']['blogger']['comments'][2]['text'], 'en', '不可覆盖已有评论', 'fixture-reply')
    cache.put('中文评论', 'en', '不可翻译中文评论', 'fixture-reply')
    cache.save()
    pending_before = cache.pending_path.read_bytes()
    cache_before = path.read_bytes()

    def unexpected(*args, **kwargs):
        pytest.fail('retained cards must not fetch, enqueue, call a model, or save the cache')

    cache = Cache(path)
    translator = Translator('openai-compatible', cache)
    monkeypatch.setattr(translator, '_openai', unexpected)
    monkeypatch.setattr(cache, 'want', unexpected)
    save_calls = []
    monkeypatch.setattr(cache, 'save', lambda: save_calls.append(True))
    now = NOW if reuse == 'same-second' else NOW + timedelta(minutes=2)
    if reuse == 'expired':
        now = NOW + timedelta(hours=37)
    options = Options(x_inbox=inbox, translator=translator)
    if reuse in ('keep-recent', 'failure'):
        options = Options(translator=translator)
    if reuse == 'keep-recent':
        dump = tmp_path / 'empty-dump'
        dump.mkdir()
        (dump / 'posts.json').write_text('{"data": [], "includes": {"users": []}}')
        (dump / '_dump.json').write_text(json.dumps({'generated_at': now.isoformat()}))
        options.x_dump = dump

    latest = run(('x',), http=unexpected, now=now, previous=previous, opts=options)
    assert validate_items_envelope(latest) == []
    first_item, second_item, miss = (next(item for item in latest['items'] if item['id'].endswith(f':{pid}'))
                                    for pid in ('123', '124', '125'))
    assert first_item['translation'] == {
        'title': '', 'summary': '已有摘要译文', 'body': body_zh, 'engine': 'fixture-first', 'label': '机器翻译',
    }
    assert second_item['translated'] is True
    assert second_item['translation']['summary'] == summary_of(body_zh)
    assert [reply.get('text_zh') for reply in first_item['blogger']['comments']] == [
        '缓存评论译文', None, '已有评论译文', None,
    ]
    assert [item['id'] for item in latest['items']] == [item['id'] for item in previous['items']]
    for item, old in zip(latest['items'], previous['items']):
        assert {key: value for key, value in item.items() if key not in ('translation', 'translated', 'blogger')} == {
            key: value for key, value in old.items() if key not in ('translation', 'translated', 'blogger')
        }
    assert miss == by_id['125']
    assert previous == first
    assert account(latest, 'karpathy')['status'] == {
        'same-package': 'ok', 'same-second': 'ok', 'expired': 'error', 'keep-recent': 'ok', 'failure': 'not_configured',
    }[reuse]
    assert not save_calls
    assert cache.pending_path.read_bytes() == pending_before
    assert path.read_bytes() == cache_before


def account(result, handle):
    return next(a for a in result['platforms'][0]['accounts'] if a['handle'] == handle)


def test_cli_reads_package_and_validates_output(tmp_path):
    when = datetime.now(timezone.utc)
    row = dict(post(handle='AndrewYNg'), published_at=when.isoformat().replace('+00:00', 'Z'))
    package(tmp_path, when=when, posts=[row])
    out = tmp_path / 'output.json'
    assert cli.main(['--platform', 'x', '--x-inbox', str(tmp_path), '--out', str(out),
                     '--translate-engine', 'none', '--no-media']) == 0
    data = json.loads(out.read_text())
    assert data['platforms'][0]['status'] == 'ok'
    assert data['items'][0]['id'] == 'x-AndrewYNg:123'
    assert data['items'][0]['image']['url'] == row['image_urls'][0]
    health = build_health([('bloggers.json', data)], data['items'], when)
    assert next(source for source in health['sources'] if source['id'] == 'x')['status'] == 'ok'


def test_empty_package_is_successful_observation(tmp_path):
    package(tmp_path)
    result = collect(tmp_path)
    assert result['items'] == []
    assert result['platforms'][0]['status'] == 'empty'
    assert account(result, 'karpathy')['last_ok_at'] == '2026-12-01T11:50:00+08:00'


@pytest.mark.parametrize('bad', ['json', 'schema', 'duplicate', 'coverage', 'url', 'image', 'text', 'future', 'oversize'])
def test_bad_newer_package_does_not_hide_good_older_package(tmp_path, bad):
    package(tmp_path, NOW - timedelta(hours=1), [post()])
    path = package(tmp_path, posts=[post()])
    payload = json.loads(path.read_text())
    if bad == 'json':
        path.write_text('{')
    elif bad == 'oversize':
        path.write_bytes(b' ' * (5 * 1024 * 1024 + 1))
    else:
        if bad == 'schema':
            payload['schema_version'] = True
        elif bad == 'duplicate':
            payload['posts'].append(post())
        elif bad == 'coverage':
            payload['checked_handles'] = payload['checked_handles'][:10]
        elif bad == 'url':
            payload['posts'][0]['url'] = 'https://example.invalid/status/123'
        elif bad == 'image':
            payload['posts'][0]['image_urls'] = ['javascript:alert(1)']
        elif bad == 'text':
            payload['posts'][0]['text'] = '\udfff'
        elif bad == 'future':
            payload['generated_at'] = '2026-12-01T03:59:00Z'
        path.write_text(json.dumps(payload))
    result = collect(tmp_path)
    assert [item['id'] for item in result['items']] == ['x-karpathy:123']
    assert account(result, 'karpathy')['last_ok_at'] == '2026-12-01T10:50:00+08:00'


def test_duplicate_post_across_hours_uses_newest_payload(tmp_path):
    package(tmp_path, NOW - timedelta(hours=1), [post(text='旧正文'), post('124')])
    package(tmp_path, posts=[post(text='新正文')])
    assert {item['id']: item['body'] for item in collect(tmp_path)['items']} == {
        'x-karpathy:123': '新正文', 'x-karpathy:124': '合成正文',
    }


def test_expired_package_is_ignored_without_deleting_files_or_old_cards(tmp_path):
    initial = collect(tmp_path)  # no inbox package yet
    assert initial['platforms'][0]['status'] == 'not_configured'
    path = package(tmp_path, posts=[post()])
    previous = collect(tmp_path)
    assert [item['id'] for item in collect(tmp_path, now=NOW + timedelta(hours=36))['items']] == ['x-karpathy:123']
    result = collect(tmp_path, previous=previous, now=NOW + timedelta(hours=36, seconds=1))
    assert path.is_file()
    assert result['items'] == previous['items']
    assert account(result, 'karpathy')['error'] == 'x_dump_stale'
    assert account(result, 'karpathy')['dump_at'] == account(previous, 'karpathy')['dump_at']
    later = collect(tmp_path, previous=result, now=NOW + timedelta(hours=38))
    assert account(later, 'karpathy')['error'] == 'x_dump_stale'
    assert later['items'] == previous['items']


def test_failed_handle_keeps_previous_card_and_last_success(tmp_path):
    first = NOW - timedelta(hours=1)
    package(tmp_path, first, [post()])
    previous = collect(tmp_path, now=first)
    package(tmp_path, posts=[post('124', 'simonw')], failed=['karpathy'])
    latest = collect(tmp_path, previous=previous)
    assert {i['id'] for i in latest['items']} == {'x-karpathy:123', 'x-simonw:124'}
    failed = account(latest, 'karpathy')
    assert (failed['status'], failed['error'], failed['last_ok_at']) == (
        'error', 'x_dump_error', account(previous, 'karpathy')['last_ok_at'])
    assert account(latest, 'simonw')['status'] == 'ok'


def test_damaged_latest_package_never_restores_stale_post_version(tmp_path):
    package(tmp_path, NOW - timedelta(hours=1), [post(text='旧正文'), post('124')])
    newest = package(tmp_path, posts=[post(text='新正文')])
    previous = collect(tmp_path)
    newest.write_text('{')
    after = collect(tmp_path, previous=previous, now=NOW + timedelta(minutes=3))
    assert {i['id']: i['body'] for i in after['items']}['x-karpathy:123'] == '新正文'
    assert account(after, 'karpathy')['dump_at'] == account(previous, 'karpathy')['dump_at']
    assert account(after, 'karpathy')['last_ok_at'] == account(previous, 'karpathy')['last_ok_at']


def test_latest_failure_merges_older_success_with_or_without_cache(tmp_path):
    first = NOW - timedelta(hours=2)
    package(tmp_path, first, [post()])
    previous = collect(tmp_path, now=first)
    second = NOW - timedelta(hours=1)
    package(tmp_path, second, [post('124')])
    package(tmp_path, failed=['karpathy'])
    for cache in (None, previous):
        result = collect(tmp_path, previous=cache)
        row = account(result, 'karpathy')
        assert row['status'] == 'error'
        assert row['last_ok_at'] == '2026-12-01T10:50:00+08:00'
        assert row['count'] == 2
        assert {i['id'] for i in result['items']} == {'x-karpathy:123', 'x-karpathy:124'}


def test_keeps_observation_across_multiple_missing_runs(tmp_path):
    inbox = tmp_path / 'inbox'
    inbox.mkdir()
    package(inbox, posts=[post()])
    previous = collect(inbox)
    missing = tmp_path / 'absent'
    early = collect(missing, previous=previous, now=NOW + timedelta(hours=1))
    assert account(early, 'karpathy')['dump_at'] == account(previous, 'karpathy')['dump_at']
    late = collect(missing, previous=early, now=NOW + timedelta(hours=37))
    assert account(late, 'karpathy')['error'] == 'x_dump_stale'
    assert late['items'] == previous['items']
    health = build_health([('bloggers.json', late)], late['items'], NOW + timedelta(hours=37))
    assert next(source for source in health['sources'] if source['id'] == 'x')['status'] == 'stale'


@pytest.mark.parametrize('new_author', ['simonw', 'karpathy'])
def test_cached_and_current_versions_share_native_post_identity(tmp_path, new_author):
    old_author = 'karpathy' if new_author == 'simonw' else 'simonw'
    first = NOW - timedelta(hours=1)
    package(tmp_path, first, [post(handle=old_author)])
    before = collect(tmp_path, now=first)
    newest = package(tmp_path, posts=[post(handle=new_author)])
    after = collect(tmp_path, previous=before)
    assert [i['id'] for i in after['items']] == [f'x-{new_author}:123']
    assert account(after, old_author)['count'] == 0
    newest.write_text('{')
    fallback = collect(tmp_path, previous=after)
    assert [i['id'] for i in fallback['items']] == [f'x-{new_author}:123']


@pytest.mark.parametrize('blank', [
    '&nbsp;', '﻿', '​‌‍⁠', '\t\n　 ﻿',
    '͏', '️', '\U000e0100', '͏️‍﻿',
])
def test_unrenderable_post_cannot_claim_a_native_id(tmp_path, blank):
    first = NOW - timedelta(hours=1)
    package(tmp_path, first, [post(text='旧好帖')])
    package(tmp_path, posts=[post('124'), dict(post(text=blank), image_urls=[])])
    result = collect(tmp_path)
    assert {i['id']: i['body'] for i in result['items']} == {
        'x-karpathy:123': '旧好帖', 'x-karpathy:124': '合成正文',
    }


@pytest.mark.parametrize('text', ['👩‍💻', 'می‌روم', '❤️', 'Café'])
def test_eligibility_does_not_rewrite_visible_post(tmp_path, text):
    package(tmp_path, posts=[dict(post(text=text), image_urls=[])])
    assert collect(tmp_path)['items'][0]['body'] == text


@pytest.mark.parametrize('text', ['﻿​', '͏ https://t.co/demo', '️ https://t.co/demo'])
def test_image_only_post_remains_renderable(tmp_path, text):
    row = post(text=text)
    package(tmp_path, posts=[row])
    result = collect(tmp_path)
    assert result['items'][0]['body'] == ''
    assert result['items'][0]['image']['url'] == row['image_urls'][0]


@pytest.mark.parametrize('images', [[], ['https://example.invalid/legacy.jpg']])
def test_legacy_cache_is_held_to_the_same_display_eligibility(tmp_path, images):
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    (legacy / '_dump.json').write_text(json.dumps({'generated_at': NOW.isoformat()}))
    (legacy / 'legacy.json').write_text(json.dumps({
        'data': [{'id': '124', 'author_id': '1', 'text': '͏', 'created_at': '2026-12-01T01:50:00Z'}],
        'includes': {'users': [{'id': '1', 'username': 'karpathy'}]},
    }))
    previous = run(('x',), now=NOW, opts=Options(x_dump=legacy))
    assert [i['id'] for i in previous['items']] == ['x-karpathy:124']
    if images:
        previous['items'][0]['image'] = {'url': images[0]}
    package(tmp_path, posts=[post()])
    result = run(('x',), now=NOW, previous=previous, opts=Options(x_inbox=tmp_path, limit=1))
    assert [i['id'] for i in result['items']] == ['x-karpathy:124' if images else 'x-karpathy:123']
    assert result['items'][0]['body'] == ('' if images else '合成正文')


def test_limit_uses_identical_subsecond_key_with_and_without_disk_cache(tmp_path):
    package(tmp_path, posts=[dict(post('124'), published_at='2026-12-01T01:20:00.100000Z'),
                             dict(post('123'), published_at='2026-12-01T01:20:00.900000Z')])
    opts = Options(x_inbox=tmp_path, limit=1)
    previous = None
    for offset in range(3):
        result = run(('x',), now=NOW + timedelta(seconds=offset), opts=opts, previous=previous)
        assert [i['id'] for i in result['items']] == ['x-karpathy:123']
        assert result['items'][0]['x_published_at'] == '2026-12-01T01:20:00.900000+00:00'
        previous = json.loads(json.dumps(result))


@pytest.mark.parametrize('new_author', ['karpathy', 'simonw'])
def test_limit_is_applied_after_cache_version_wins(tmp_path, new_author):
    first = NOW - timedelta(hours=1)
    newest = package(tmp_path, posts=[dict(post(handle=new_author, text='新版'),
                                           published_at='2026-12-01T01:20:00Z')])
    opts = Options(x_inbox=tmp_path, limit=1)
    previous = run(('x',), now=NOW, opts=opts)
    assert [i['id'] for i in previous['items']] == [f'x-{new_author}:123']
    package(tmp_path, first, [dict(post(text='旧版'), published_at='2026-12-01T01:50:00Z'),
                              dict(post('124'), published_at='2026-12-01T01:40:00Z')])
    newest.write_text('{')
    after = run(('x',), now=NOW, opts=opts, previous=previous)
    expected = {'x-karpathy:124'}
    if new_author == 'simonw':
        expected.add('x-simonw:123')
    assert {i['id'] for i in after['items']} == expected


def test_symlink_and_temp_package_are_not_read(tmp_path):
    path = package(tmp_path, posts=[post()])
    temp = path.with_suffix('.tmp')
    path.rename(temp)
    assert collect(tmp_path)['items'] == []
    path.symlink_to(temp)
    assert collect(tmp_path)['items'] == []


def test_inbox_dir_guard_allows_0755_and_rejects_ancestor_symlink_0777_aliases_and_wrong_dev(tmp_path, monkeypatch):
    import os
    from rebang import private_file

    home = tmp_path.resolve() / 'home'
    stage = home / 'projects' / 'shiguang-news-publish' / 'x-inbox-stage'
    stage.mkdir(parents=True, mode=0o755)
    for p in (home, home / 'projects', home / 'projects' / 'shiguang-news-publish', stage):
        p.chmod(0o755)
    package(stage, posts=[post('501', text='内盘正常包')])
    monkeypatch.setattr(private_file, 'account_home', lambda: str(home))

    # Production default 0755 passes in strict internal-only mode.
    ok = run(('x',), now=NOW, opts=Options(x_inbox=stage, x_inbox_internal_only=True))
    assert [i['id'] for i in ok['items']] == ['x-karpathy:501']

    # Group/world-writable 0777 or 0775 is rejected as x_inbox_invalid.
    for bad_mode in (0o777, 0o775):
        stage.chmod(bad_mode)
        try:
            bad = run(('x',), now=NOW, opts=Options(x_inbox=stage, x_inbox_internal_only=True))
            assert bad['items'] == []
            assert account(bad, 'karpathy')['error'] == 'x_inbox_invalid'
        finally:
            stage.chmod(0o755)

    # Ancestor symlink (home/projects -> external) is rejected without following.
    ext = tmp_path.resolve() / 'ext-disk'
    ext_stage = ext / 'shiguang-news-publish' / 'x-inbox-stage'
    ext_stage.mkdir(parents=True, mode=0o755)
    package(ext_stage, posts=[post('502', text='外盘包')])
    home2 = tmp_path.resolve() / 'home2'
    home2.mkdir(mode=0o755)
    (home2 / 'projects').symlink_to(ext)
    monkeypatch.setattr(private_file, 'account_home', lambda: str(home2))
    link_res = run(('x',), now=NOW, opts=Options(
        x_inbox=home2 / 'projects' / 'shiguang-news-publish' / 'x-inbox-stage',
        x_inbox_internal_only=True,
    ))
    assert link_res['items'] == []
    assert account(link_res, 'karpathy')['error'] == 'x_inbox_invalid'

    # Case/slash/Data external volume aliases rejected in internal-only mode.
    monkeypatch.setattr(private_file, 'account_home', lambda: str(home))
    for alias in (
        '//Volumes/kwin_SSD/Development/shiguang-data/x-inbox',
        '/volumes/kwin_SSD/x-inbox',
        '/System/Volumes/Data/Volumes/kwin_SSD/x-inbox',
        '/Volumes/资料盘/x-inbox',
    ):
        res = run(('x',), now=NOW, opts=Options(x_inbox=alias, x_inbox_internal_only=True))
        assert res['items'] == []
        assert account(res, 'karpathy')['error'] == 'x_inbox_invalid'

    # Different st_dev rejected.
    target_stat = os.lstat(stage)
    real_fstat = os.fstat

    def fake_dev_fstat(fd):
        info = real_fstat(fd)
        if (info.st_dev, info.st_ino) == (target_stat.st_dev, target_stat.st_ino):
            vals = list(info)
            vals[2] = info.st_dev + 777
            return os.stat_result(vals)
        return info

    monkeypatch.setattr(private_file.os, 'fstat', fake_dev_fstat)
    dev_res = run(('x',), now=NOW, opts=Options(x_inbox=stage, x_inbox_internal_only=True))
    assert dev_res['items'] == []
    assert account(dev_res, 'karpathy')['error'] == 'x_inbox_invalid'
