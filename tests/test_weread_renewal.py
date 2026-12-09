"""微信读书会话自动续期（offline only, synthetic tokens, temporary homes; never touches a real session).

Edge cases:
- login keeps getLoginInfo's refreshToken as `rt`; no refreshToken / an unsafe one → old format, no error;
- the renewal request: POST /web/login/renewal, wr_rt only on this request, Cookie only via stdin config,
  never follows redirects; a 100 Continue before the real response is skipped;
- renewal answers: new wr_skey in Set-Cookie (and optional new wr_rt) → success; errCode -2012, 401,
  login redirect, no Set-Cookie, a deleted (empty) wr_skey, a wr_skey with config-changing characters,
  another user's wr_vid, a network failure → failure, and the old file stays byte-for-byte the same;
- old-format files (no rt, or an unsafe rt) still load and are never renewed;
- writing back fails half-way (short write, failed rename) → no half file, no temp file, the old file
  is unchanged, and the round uses the new session for itself (`renewed_unsaved`);
- two rounds at once: the directory lock makes the second one re-read and reuse the first one's
  result (`fresh`), so renewal runs exactly once and the file is always whole valid JSON;
- a busy lock or an unsafe folder only skips renewal; the round never fails because of renewal and
  still marks login_expired when the server says so.
"""
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
import subprocess
import threading
import time

import pytest

from rebang import private_file
from rebang.bloggers import run as runmod
from rebang.bloggers import weread
from rebang.translate import Cache, Translator

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
RT = 'RT-synthetic-1'
NEW_SKEY = 'SKEY-synthetic-new'


def OK(session):
    return True


@pytest.fixture(autouse=True)
def no_real_curl(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f'offline test tried to run a subprocess: {args[:1]}')
    monkeypatch.setattr(weread.subprocess, 'run', refuse)


@pytest.fixture
def folder(tmp_path):
    path = tmp_path.resolve() / 'home' / '.config' / 'rebang'
    path.mkdir(parents=True, mode=0o700)
    path.chmod(0o700)
    return path


def write_session(folder, **extra):
    path = folder / 'weread-session.json'
    record = {'vid': '12345', 'skey': 'SKEY-synthetic-old', 'saved_at': '2026-12-09T09:21:00+00:00', **extra}
    path.write_text(json.dumps(record))
    path.chmod(0o600)
    return path


class FakeCurl:
    """Stands in for subprocess.run with curl `include` output: headers, blank line, body, then -w tail."""

    def __init__(self, code='200', headers=(), body='{"succ":1}', location='', continue_first=False):
        self.code, self.headers, self.body, self.location = code, list(headers), body, location
        self.continue_first, self.configs = continue_first, []

    def __call__(self, args, input, **kwargs):
        self.configs.append(input)
        head = f'HTTP/1.1 {self.code} X\r\n' + ''.join(f'{h}\r\n' for h in self.headers) + '\r\n'
        if self.continue_first:
            head = 'HTTP/1.1 100 Continue\r\n\r\n' + head
        return subprocess.CompletedProcess(args, 0, stdout=f'{head}{self.body}\n{self.code} {self.location}', stderr='')


def good_curl(**kw):
    return FakeCurl(headers=['Content-Type: application/json',
                             f'Set-Cookie: wr_skey={NEW_SKEY}; Path=/; Domain=.weread.qq.com; HttpOnly',
                             'Set-Cookie: wr_rt=RT-synthetic-2; Path=/'], **kw)


# ---------- login keeps the refresh token ----------

def login_with(tmp_path, info):
    def get(url, session=None, timeout=25):
        return {'uid': 'u-1'} if url.endswith('getLoginUid') else info
    logs = []
    sess = tmp_path / 'cfg' / 'weread-session.json'
    assert weread.login(wait=30, session_path=sess, get=get, log=logs.append) is True
    return sess, logs


def test_login_stores_refresh_token_without_printing_it(tmp_path):
    sess, logs = login_with(tmp_path, {'succeed': True, 'webLoginVid': 7, 'accessToken': 'AT-1', 'refreshToken': RT})
    data = weread.load_session(sess)
    assert sorted(data) == ['rt', 'saved_at', 'skey', 'vid'] and data['rt'] == RT
    assert oct(sess.stat().st_mode & 0o777) == '0o600'
    assert RT not in ''.join(logs) and 'AT-1' not in ''.join(logs)


@pytest.mark.parametrize('rt', [None, '', 'a" output = "/tmp/x', 'x' * 3000, 'a;b', 'a b', 'a\\b', 'a,b', 123])
def test_login_without_usable_refresh_token_writes_old_format(tmp_path, rt):
    info = {'succeed': True, 'webLoginVid': 7, 'accessToken': 'AT-1'}
    if rt is not None:
        info['refreshToken'] = rt
    sess, _ = login_with(tmp_path, info)
    assert 'rt' not in weread.load_session(sess)


# ---------- old-format files ----------

@pytest.mark.parametrize('extra', [{}, {'rt': ''}, {'rt': None}, {'rt': 'bad "quote'}, {'rt': ['x']}])
def test_old_or_unsafe_rt_file_loads_and_is_not_renewed(folder, extra):
    path = write_session(folder, **extra)
    before = path.read_bytes()

    def renew(_):
        raise AssertionError('must not renew without rt')
    session, status = weread.refresh_session(path, renew=renew, now=NOW, verify=OK)
    assert status == 'no_rt' and session['skey'] == 'SKEY-synthetic-old' and 'rt' not in session
    assert path.read_bytes() == before


def test_curl_never_writes_an_unsafe_rt_into_config(folder):
    curl = good_curl()
    with pytest.raises(weread.WereadError) as exc:
        weread._curl(weread.RENEW_URL, {'vid': '1', 'skey': 'k', 'rt': 'a"\nurl = "https://evil'}, 5, '*/*',
                     run=curl, with_rt=True)
    assert exc.value.code == 'session_incomplete' and curl.configs == []


def test_normal_requests_do_not_carry_rt(folder):
    curl = FakeCurl(code='200', body='{}')
    weread._curl('https://weread.qq.com/api/x', {'vid': '1', 'skey': 'k', 'rt': RT}, 5, '*/*', run=curl)
    assert 'wr_rt' not in curl.configs[0] and RT not in curl.configs[0]


# ---------- the renewal request ----------

@pytest.mark.parametrize('continue_first', [False, True])
def test_renew_success_takes_new_skey_and_rt(continue_first):
    curl = good_curl(continue_first=continue_first)
    new = weread.renew_session({'vid': '12345', 'skey': 'old', 'rt': RT, 'saved_at': 's'}, run=curl)
    assert new == {'vid': '12345', 'skey': NEW_SKEY, 'rt': 'RT-synthetic-2', 'saved_at': 's'}
    config = curl.configs[0].splitlines()
    assert 'url = "https://weread.qq.com/web/login/renewal"' in config
    assert 'request = "POST"' in config and 'include' in config and 'globoff' in config
    assert 'data-raw = "{\\"rq\\":\\"%2Fweb%2Fbook%2Fread\\"}"' in config
    assert f'cookie = "wr_vid=12345; wr_skey=old; wr_rt={RT}"' in config
    assert not any(line.startswith('location') for line in config)


def test_renew_keeps_old_rt_when_server_does_not_rotate_it():
    curl = FakeCurl(headers=[f'set-cookie: wr_skey={NEW_SKEY}; Path=/'])
    assert weread.renew_session({'vid': '1', 'skey': 'old', 'rt': RT}, run=curl)['rt'] == RT


@pytest.mark.parametrize('reply, code', [
    (dict(body='{"errCode":-2012,"errMsg":"登录超时"}'), 'login_expired'),
    (dict(code='401', body='{}'), 'login_expired'),
    (dict(code='302', location='https://weread.qq.com/#login', body=''), 'login_expired'),
    (dict(code='500', body='{}'), 'http_500'),
    (dict(headers=[], body='{"succ":1}'), 'renew_no_token'),
    (dict(headers=['Set-Cookie: wr_skey=; Expires=Thu, 01 Jan 1970 00:00:00 GMT'], body='{}'), 'renew_no_token'),
    (dict(headers=['Set-Cookie: wr_skey=a"b; Path=/'], body='{}'), 'renew_no_token'),
    (dict(headers=[f'Set-Cookie: wr_skey={NEW_SKEY}', 'Set-Cookie: wr_vid=999'], body='{}'), 'renew_other_user'),
])
def test_renew_failures(reply, code):
    with pytest.raises(weread.WereadError) as exc:
        weread.renew_session({'vid': '1', 'skey': 'old', 'rt': RT}, run=FakeCurl(**reply))
    assert exc.value.code == code


def test_renew_body_access_token_is_accepted_when_no_cookie():
    curl = FakeCurl(headers=[], body=json.dumps({'accessToken': NEW_SKEY}))
    assert weread.renew_session({'vid': '1', 'skey': 'old', 'rt': RT}, run=curl)['skey'] == NEW_SKEY


def test_renew_network_failure():
    def broken(*a, **k):
        raise OSError('offline')
    with pytest.raises(weread.WereadError) as exc:
        weread.renew_session({'vid': '1', 'skey': 'old', 'rt': RT}, run=broken)
    assert exc.value.code == 'network'


# ---------- refresh_session: write back ----------

def no_temp_files(folder):
    return sorted(p.name for p in folder.iterdir()) == ['weread-session.json']


def test_refresh_success_writes_back_atomically(folder):
    path = write_session(folder, rt=RT)
    session, status = weread.refresh_session(
        path, renew=lambda s: weread.renew_session(s, run=good_curl()), now=NOW, verify=OK)
    assert status == 'renewed' and session['skey'] == NEW_SKEY
    data = weread.load_session(path)
    assert data['skey'] == NEW_SKEY and data['rt'] == 'RT-synthetic-2'
    assert data['saved_at'] == '2026-12-09T09:21:00+00:00' and data['renewed_at'] == NOW.isoformat()
    assert oct(path.stat().st_mode & 0o777) == '0o600' and oct(folder.stat().st_mode & 0o777) == '0o700'
    assert path.stat().st_nlink == 1 and private_file.check_private(path) and no_temp_files(folder)


@pytest.mark.parametrize('code', ['network', 'login_expired', 'renew_no_token', 'http_502'])
def test_refresh_failure_keeps_old_file_and_session(folder, code):
    path = write_session(folder, rt=RT)
    before = path.read_bytes()

    def renew(_):
        raise weread.WereadError(code)
    session, status = weread.refresh_session(path, renew=renew, now=NOW, verify=OK)
    assert status == (code if code.startswith('renew_') else f'renew_{code}')
    assert session['skey'] == 'SKEY-synthetic-old' and path.read_bytes() == before and no_temp_files(folder)


@pytest.mark.parametrize('bad', [None, {}, {'vid': '12345', 'skey': 'x"y'}, {'vid': '999', 'skey': 'ok'}])
def test_refresh_rejects_odd_renew_results(folder, bad):
    path = write_session(folder, rt=RT)
    before = path.read_bytes()
    session, status = weread.refresh_session(path, renew=lambda s: bad, now=NOW, verify=OK)
    assert status == 'renew_failed' and session['skey'] == 'SKEY-synthetic-old' and path.read_bytes() == before


def test_refresh_unexpected_exception_is_contained(folder):
    path = write_session(folder, rt=RT)

    def renew(_):
        raise RuntimeError('boom')
    assert weread.refresh_session(path, renew=renew, now=NOW, verify=OK)[1] == 'renew_failed'


def test_short_write_leaves_no_half_file(folder, monkeypatch):
    path = write_session(folder, rt=RT)
    before = path.read_bytes()
    real_write = os.write

    def half_then_fail(fd, data):
        real_write(fd, bytes(data[:5]))
        raise OSError('disk full')
    monkeypatch.setattr(private_file.os, 'write', half_then_fail)
    session, status = weread.refresh_session(path, renew=lambda s: {**s, 'skey': NEW_SKEY}, now=NOW, verify=OK)
    monkeypatch.undo()
    assert status == 'renewed_unsaved' and session['skey'] == NEW_SKEY
    assert path.read_bytes() == before and no_temp_files(folder)


def test_failed_rename_leaves_no_temp_file(folder, monkeypatch):
    path = write_session(folder, rt=RT)
    before = path.read_bytes()

    def refuse(*a, **k):
        raise OSError('rename failed')
    monkeypatch.setattr(private_file.os, 'replace', refuse)
    _, status = weread.refresh_session(path, renew=lambda s: {**s, 'skey': NEW_SKEY}, now=NOW, verify=OK)
    monkeypatch.undo()
    assert status == 'renewed_unsaved' and path.read_bytes() == before and no_temp_files(folder)


# ---------- refresh_session: concurrency ----------

def test_recently_renewed_file_is_reused(folder):
    path = write_session(folder, rt=RT, renewed_at=(NOW - timedelta(minutes=3)).isoformat())

    def renew(_):
        raise AssertionError('another round renewed 3 minutes ago')
    session, status = weread.refresh_session(path, renew=renew, now=NOW, verify=OK)
    assert status == 'fresh' and session['skey'] == 'SKEY-synthetic-old'


@pytest.mark.parametrize('stamp', [(NOW - timedelta(minutes=11)).isoformat(), 'garbage', '2026-12-09T12:00:00',
                                   (NOW + timedelta(minutes=5)).isoformat()])
def test_old_naive_or_future_renewed_at_renews_again(folder, stamp):
    path = write_session(folder, rt=RT, renewed_at=stamp)
    _, status = weread.refresh_session(path, renew=lambda s: {**s, 'skey': NEW_SKEY}, now=NOW, verify=OK)
    assert status == 'renewed'


def test_two_rounds_at_once_renew_once_and_never_corrupt(folder):
    path = write_session(folder, rt=RT)
    calls, results = [], []
    started = threading.Event()

    def slow_renew(session):
        calls.append(session['skey'])
        started.set()
        time.sleep(0.3)
        return {**session, 'skey': NEW_SKEY, 'rt': 'RT-synthetic-2'}

    def round_():
        results.append(weread.refresh_session(path, renew=slow_renew, now=NOW, verify=OK))
    first = threading.Thread(target=round_)
    first.start()
    started.wait(5)
    second = threading.Thread(target=round_)
    second.start()
    first.join(10)
    second.join(10)
    assert calls == ['SKEY-synthetic-old']
    assert sorted(status for _, status in results) == ['fresh', 'renewed']
    assert {session['skey'] for session, _ in results} == {NEW_SKEY}
    assert json.loads(path.read_text())['skey'] == NEW_SKEY and no_temp_files(folder)


def test_busy_lock_skips_renewal(folder):
    path = write_session(folder, rt=RT)
    holder = os.open(folder, os.O_RDONLY)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        session, status = weread.refresh_session(path, renew=lambda s: pytest.fail('locked'), now=NOW, wait=0, verify=OK)
    finally:
        os.close(holder)
    assert status == 'renew_lock_busy' and session['skey'] == 'SKEY-synthetic-old'


def test_shared_folder_skips_renewal(folder):
    path = write_session(folder, rt=RT)
    session = weread.load_session(path)
    folder.chmod(0o755)
    try:
        got, status = weread.refresh_session(path, session=session, renew=lambda s: pytest.fail('unsafe'), now=NOW, verify=OK)
    finally:
        folder.chmod(0o700)
    assert status == 'renew_lock_unsafe' and got == session


# ---------- in the collection round ----------

def round_opts(tmp_path, path, get, renew):
    o = runmod.Options(pause=0, translator=Translator(engine='cache', cache=Cache(tmp_path / 'cache.json')))
    o.weread_session = str(path)
    o.weread_books = tmp_path / 'books.json'
    o.weread_get = get
    o.weread_renew = renew
    return o


def wechat_rows(env):
    wechat = next(p for p in env['platforms'] if p['id'] == 'wechat')
    return [a for a in wechat['accounts'] if a.get('error') != 'wechat_weread_qr' and a['status'] != 'not_configured'
            and 'renew' in a]


def offline_http(*a, **k):
    raise OSError('offline')


def test_round_uses_renewed_session(tmp_path, folder):
    path = write_session(folder, rt=RT)
    seen = set()

    def get(url, session=None, timeout=25):
        seen.add(session['skey'])
        if '/api/userInfo?' in url:          # the round checks the new skey before writing it back
            return {'userVid': 12345}
        raise weread.WereadError('login_expired')
    env = runmod.run(('wechat',), http=offline_http, now=NOW,
                     opts=round_opts(tmp_path, path, get, lambda s: {**s, 'skey': NEW_SKEY}), sleep=lambda s: None)
    assert seen == {NEW_SKEY} and weread.load_session(path)['skey'] == NEW_SKEY
    assert {r['renew'] for r in wechat_rows(env)} == {'renewed'}


def test_round_keeps_old_skey_when_new_one_is_not_confirmed(tmp_path, folder):
    path = write_session(folder, rt=RT)
    before = path.read_bytes()
    seen = []

    def get(url, session=None, timeout=25):
        seen.append((url.split('?')[0].rsplit('/', 1)[-1], session['skey']))
        if '/api/userInfo?' in url:
            raise weread.WereadError('login_expired')     # the "renewed" skey does not work
        raise weread.WereadError('login_expired')
    env = runmod.run(('wechat',), http=offline_http, now=NOW,
                     opts=round_opts(tmp_path, path, get, lambda s: {**s, 'skey': NEW_SKEY}), sleep=lambda s: None)
    assert seen[0] == ('userInfo', NEW_SKEY)
    assert {skey for _, skey in seen[1:]} == {'SKEY-synthetic-old'}
    assert path.read_bytes() == before
    assert {r['renew'] for r in wechat_rows(env)} == {'renew_unverified'}


def test_round_renew_failure_still_marks_expired_and_finishes(tmp_path, folder):
    path = write_session(folder, rt=RT)
    before = path.read_bytes()

    def get(url, session=None, timeout=25):
        assert session['skey'] == 'SKEY-synthetic-old'
        raise weread.WereadError('login_expired')

    def renew(_):
        raise weread.WereadError('network')
    env = runmod.run(('wechat',), http=offline_http, now=NOW, opts=round_opts(tmp_path, path, get, renew),
                     sleep=lambda s: None)
    rows = wechat_rows(env)
    assert rows and {r['status'] for r in rows} == {'login_expired'} and {r['renew'] for r in rows} == {'renew_network'}
    assert path.read_bytes() == before


def test_round_with_old_format_file_never_renews(tmp_path, folder):
    path = write_session(folder)

    def get(url, session=None, timeout=25):
        raise weread.WereadError('login_expired')
    env = runmod.run(('wechat',), http=offline_http, now=NOW,
                     opts=round_opts(tmp_path, path, get, lambda s: pytest.fail('old format')), sleep=lambda s: None)
    rows = wechat_rows(env)
    assert rows and {r['status'] for r in rows} == {'login_expired'} and {r['renew'] for r in rows} == {'no_rt'}


# ---------- 2026-12-10: the rescan saved no rt ----------
# Root cause (public web bundle): the QR flow's getLoginInfo handler only reads accessToken/webLoginVid;
# refreshToken only shows up on the WeChat-OAuth getCode path. So for QR login the refresh token, if any,
# comes as an httpOnly Set-Cookie wr_rt, and its usual shape (web@…~…, or URL-encoded with %) failed the
# vid/skey charset. Login now reads Set-Cookie, accepts @ ~ % for rt only, and logs key names only.

COOKIE_RT = 'web@Syn3tic~Abc_WL'
ENCODED_RT = 'web%40Syn3tic~Abc_WL'


class CookieGet:
    """login's default getter shape: callable for getLoginUid, .with_cookies for getLoginInfo."""

    def __init__(self, info, cookies):
        self.info, self.cookies = info, cookies

    def __call__(self, url, session=None, timeout=25):
        return {'uid': 'u-1'}

    def with_cookies(self, url, timeout=25):
        assert '/api/auth/getLoginInfo?' in url
        return self.info, self.cookies


def login_cookies(tmp_path, info, cookies):
    logs = []
    sess = tmp_path / 'cfg' / 'weread-session.json'
    assert weread.login(wait=30, session_path=sess, get=CookieGet(info, cookies), log=logs.append) is True
    return weread.load_session(sess), json.loads(logs[-1])['renewal'], ''.join(logs)


BASE_INFO = {'succeed': True, 'webLoginVid': 7, 'accessToken': 'AT-1', 'logicCode': ''}


@pytest.mark.parametrize('cookie_rt', [COOKIE_RT, ENCODED_RT, 'plainRT-1'])
def test_login_takes_rt_from_set_cookie(tmp_path, cookie_rt):
    data, diag, logs = login_cookies(tmp_path, dict(BASE_INFO), {'wr_rt': cookie_rt, 'wr_vid': '7', 'wr_skey': 'AT-1'})
    assert data['rt'] == cookie_rt
    assert diag['rt'] == 'saved' and diag['source'] == 'cookie' and diag['cookie_names'] == ['wr_rt', 'wr_skey', 'wr_vid']
    assert cookie_rt not in logs and 'AT-1' not in logs


def test_login_body_refresh_token_with_at_and_tilde_is_kept(tmp_path):
    data, diag, logs = login_cookies(tmp_path, {**BASE_INFO, 'refreshToken': COOKIE_RT}, {})
    assert data['rt'] == COOKIE_RT and diag['source'] == 'body' and diag['rt_len'] == {'body': '1-64'}
    assert COOKIE_RT not in logs


def test_login_cookie_wins_over_body_and_bad_cookie_falls_back_to_body(tmp_path):
    data, diag, _ = login_cookies(tmp_path, {**BASE_INFO, 'refreshToken': 'body-rt'}, {'wr_rt': 'cookie-rt'})
    assert data['rt'] == 'cookie-rt' and diag['source'] == 'cookie'
    data, diag, _ = login_cookies(tmp_path, {**BASE_INFO, 'refreshToken': 'body-rt'}, {'wr_rt': 'a"b'})
    assert data['rt'] == 'body-rt' and diag['source'] == 'body' and diag['rejected'] == ['cookie']


def test_login_without_any_rt_reports_key_names_only(tmp_path):
    data, diag, logs = login_cookies(tmp_path, dict(BASE_INFO), {'wr_vid': '7', 'wr_skey': 'AT-1'})
    assert 'rt' not in data
    assert diag == {'rt': 'missing', 'source': None, 'rejected': [], 'rt_len': {},
                    'info_keys': ['accessToken', 'logicCode', 'succeed', 'webLoginVid'],
                    'cookie_names': ['wr_skey', 'wr_vid']}
    assert 'AT-1' not in logs


def test_login_with_only_unusable_rt_says_rejected_with_length_bucket(tmp_path):
    data, diag, logs = login_cookies(tmp_path, {**BASE_INFO, 'refreshToken': 'x' * 3000}, {'wr_rt': 'a b'})
    assert 'rt' not in data
    assert diag['rt'] == 'rejected' and diag['rejected'] == ['cookie', 'body']
    assert diag['rt_len'] == {'cookie': '1-64', 'body': '>2048'} and 'x' * 50 not in logs


def test_login_default_getter_reads_set_cookie_through_curl(tmp_path, monkeypatch):
    """The real http_json path (curl include output), offline: getLoginUid, then getLoginInfo with Set-Cookie."""
    configs = []

    def fake_run(args, input, **kwargs):
        configs.append(input)
        url = next(line for line in input.splitlines() if line.startswith('url = '))[7:-1]
        if url.endswith('/api/auth/getLoginUid'):
            body = '{"uid": "u-1"}'
            return subprocess.CompletedProcess(args, 0, stdout=f'{body}\n200 ', stderr='')
        assert 'include' in input.splitlines()
        head = ('HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                f'Set-Cookie: wr_rt={ENCODED_RT}; Path=/; Domain=.weread.qq.com; HttpOnly\r\n'
                'Set-Cookie: wr_skey=AT-1; Path=/\r\n\r\n')
        body = json.dumps(BASE_INFO)
        return subprocess.CompletedProcess(args, 0, stdout=f'{head}{body}\n200 ', stderr='')
    monkeypatch.setattr(weread.subprocess, 'run', fake_run)
    logs = []
    sess = tmp_path / 'cfg' / 'weread-session.json'
    assert weread.login(wait=30, session_path=sess, log=logs.append) is True
    assert weread.load_session(sess)['rt'] == ENCODED_RT
    assert json.loads(logs[-1])['renewal']['source'] == 'cookie' and ENCODED_RT not in ''.join(logs)
    assert not any('cookie = ' in c for c in configs)     # login requests never send a Cookie


@pytest.mark.parametrize('reply, code', [
    (dict(code='302', location='https://weread.qq.com/#login', body=''), 'login_expired'),
    (dict(body='{"errCode": -2012}'), 'login_expired'),
    (dict(body='[1]'), 'http_200_not_object'),
])
def test_http_json_cookies_failures(reply, code):
    with pytest.raises(weread.WereadError) as exc:
        weread.http_json_cookies('https://weread.qq.com/api/auth/getLoginInfo?uid=u', run=FakeCurl(**reply))
    assert exc.value.code == code


def test_rt_with_at_tilde_percent_goes_into_curl_cookie_and_quotes_never_do():
    curl = FakeCurl(headers=[f'Set-Cookie: wr_skey={NEW_SKEY}'])
    weread.renew_session({'vid': '1', 'skey': 'old', 'rt': ENCODED_RT}, run=curl)
    assert f'cookie = "wr_vid=1; wr_skey=old; wr_rt={ENCODED_RT}"' in curl.configs[0].splitlines()
    for bad in ('a"b', 'a\\b', 'a;b', 'a b', 'a,b', 'a\nb', ''):
        with pytest.raises(weread.WereadError):
            weread._curl(weread.RENEW_URL, {'vid': '1', 'skey': 'k', 'rt': bad}, 5, '*/*', run=curl, with_rt=True)
    assert len(curl.configs) == 1


def test_renew_rotated_rt_with_at_and_tilde_is_kept():
    curl = FakeCurl(headers=[f'Set-Cookie: wr_skey={NEW_SKEY}', f'Set-Cookie: wr_rt={COOKIE_RT}'])
    assert weread.renew_session({'vid': '1', 'skey': 'old', 'rt': RT}, run=curl)['rt'] == COOKIE_RT


# ---------- review follow-up ①: confirm the new skey before writing it back ----------

@pytest.mark.parametrize('failure', [weread.WereadError('login_expired'), weread.WereadError('user_unconfirmed'),
                                     weread.WereadError('network'), RuntimeError('boom')])
def test_unconfirmed_new_skey_is_not_written_and_old_one_is_used(folder, failure):
    path = write_session(folder, rt=RT)
    before = path.read_bytes()
    checked = []

    def verify(session):
        checked.append(session['skey'])
        raise failure
    session, status = weread.refresh_session(path, renew=lambda s: {**s, 'skey': NEW_SKEY}, now=NOW, verify=verify)
    assert checked == [NEW_SKEY] and status == 'renew_unverified'
    assert session['skey'] == 'SKEY-synthetic-old' and path.read_bytes() == before and no_temp_files(folder)


@pytest.mark.parametrize('answer', [{'userVid': 999}, {}, {'userVid': None}])
def test_confirm_user_rejects_other_or_missing_user(answer):
    with pytest.raises(weread.WereadError) as exc:
        weread.confirm_user({'vid': '12345', 'skey': 'k'}, get=lambda url, session=None: answer)
    assert exc.value.code == 'user_unconfirmed'


def test_confirm_user_accepts_numeric_user_vid():
    seen = []

    def get(url, session=None):
        seen.append((url, session['skey']))
        return {'userVid': 12345}
    assert weread.confirm_user({'vid': '12345', 'skey': NEW_SKEY}, get=get) is True
    assert seen == [('https://weread.qq.com/api/userInfo?userVid=12345', NEW_SKEY)]


@pytest.mark.parametrize('extra, renewable', [({'rt': ENCODED_RT}, True), ({}, False)])
def test_status_says_whether_file_can_renew_without_values(folder, monkeypatch, capsys, extra, renewable):
    path = write_session(folder, **extra)
    monkeypatch.setattr(weread, 'http_json', lambda url, session=None, timeout=25: {'userVid': 12345})
    assert weread.main(['status', '--session', str(path)]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)['renewable'] is renewable and ENCODED_RT not in out and 'SKEY' not in out
