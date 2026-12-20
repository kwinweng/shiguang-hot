"""PR-851-C 离线合成与红队单测：纯终端微博扫码登录（python3 -m rebang.bloggers.weibo login）。

全部使用合成/mock 数据，不联网、不读取 ~/.config/rebang/*、不碰 tg.db 或 .env。
"""
import io
import json
import os
import stat
import subprocess
import tempfile
import urllib.error
from pathlib import Path
import pytest

from rebang import private_file
from rebang.bloggers import weibo as weibo_mod

SYNTH_QRID = 'SYNTHETIC_QRID_TOKEN_987654321'
SYNTH_ALT = 'SYNTHETIC_ALT_TICKET_ABCDEF123456'
SYNTH_TICKET = 'ST-SYNTHETIC-WBSSO-TICKET-99887766'
SYNTH_SUB = '_2A25SYNTHETIC_SUB_SECRET_TOKEN_XYZ'
SYNTH_SUBP = '0033WrSXqPxfM72-SYNTHETIC_SUBP_SECRET'
SYNTH_SINA_SUB = '_2A25SYNTHETIC_SINA_ONLY_SUB_BAD'
SYNTH_SINA_SUBP = '0033WrSXqPxfM72-SYNTHETIC_SINA_SUBP_BAD'
SYNTH_CN_SUB = '_2A25SYNTHETIC_WEIBOCN_SUB_BAD'
SYNTH_CN_SUBP = '0033WrSXqPxfM72-SYNTHETIC_WEIBOCN_SUBP_BAD'
SYNTH_ALF = '1800000000_SYNTHETIC_ALF'
OLD_COOKIE = 'SUB=OLD_EXISTING_COOKIE_VALUE_DO_NOT_OVERWRITE; SUBP=OLD_SUBP'


def _priv_dir(tmp_path, name='cfg'):
    d = tmp_path / name
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _seed_old_cookie(tmp_path):
    cfg = _priv_dir(tmp_path, 'rebang')
    cookie_path = cfg / 'weibo-cookie.txt'
    private_file.write_private(cookie_path, OLD_COOKIE + '\n')
    return cookie_path


def _qr_image_body(qrid=SYNTH_QRID, scan_url=None):
    scan = scan_url or f'https://passport.weibo.cn/signin/qrcode/scan?qr={qrid}'
    from urllib.parse import quote
    img = f'//v2.qr.weibo.cn/inf/gen?api_key=test&data={quote(scan, safe="")}'
    return 'window.STK_1 && STK_1(' + json.dumps({'retcode': 20000000, 'msg': 'succ', 'data': {'qrid': qrid, 'image': img}}) + ');'


def _check_body(retcode, alt=None):
    payload = {'retcode': retcode, 'msg': 'ok', 'data': {}}
    if alt is not None:
        payload['data']['alt'] = alt
    return 'window.STK_1 && STK_1(' + json.dumps(payload) + ');'


def _sso_body(retcode='0', cross_urls=None, ticket=None):
    payload = {'retcode': retcode, 'uid': '1560906700', 'nick': 'synth'}
    if cross_urls is not None:
        payload['crossDomainUrlList'] = list(cross_urls)
    if ticket is not None:
        payload['ticket'] = ticket
    return 'window.STK_1 && STK_1(' + json.dumps(payload) + ');'


def _assert_no_secrets(*blobs):
    joined = '\n'.join(str(b) for b in blobs)
    for secret in (
        SYNTH_QRID, SYNTH_ALT, SYNTH_TICKET, SYNTH_SUB, SYNTH_SUBP, SYNTH_ALF,
        SYNTH_SINA_SUB, SYNTH_SINA_SUBP, SYNTH_CN_SUB, SYNTH_CN_SUBP,
        OLD_COOKIE, 'signin/qrcode/scan',
    ):
        assert secret not in joined, f'secret leaked: {secret}'


# ---------- 1. 完整成功链路 + 写前校验 + 0600 落盘 + 零泄漏 ----------

def test_login_happy_path_verifies_before_writing_0600_and_leaks_nothing(tmp_path, capsys):
    cookie_path = _priv_dir(tmp_path, 'rebang') / 'weibo-cookie.txt'
    qr_dir = _priv_dir(tmp_path, 'qr')
    qr_png = qr_dir / 'weibo-qr.png'
    seen_urls = []
    verified_cookies = []
    logs = []
    check_seq = iter([
        _check_body(50114001),                  # 未扫码
        _check_body(50114002),                  # 已扫码待确认
        _check_body(50114002),                  # 重复已扫码不刷屏
        _check_body(20000000, alt=SYNTH_ALT),   # 已确认拿到 alt
    ])

    def fake_fetch(url):
        seen_urls.append(url)
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            assert SYNTH_QRID in url
            return next(check_seq), {}
        if '/sso/login.php' in url:
            assert SYNTH_ALT in url
            return _sso_body(cross_urls=[
                'https://weibo.com/sso/login?ticket=ok1',
                'https://passport.sina.cn/crossdomain?skip=1',  # 非白名单域：严禁请求
                'https://evil.example/steal?skip=2',            # 恶意外域：严禁请求
            ]), {'ALF': SYNTH_ALF}
        if url == 'https://weibo.com/sso/login?ticket=ok1':
            return '{}', {'SUB': SYNTH_SUB, 'SUBP': SYNTH_SUBP}
        raise AssertionError(f'unexpected fetch url: {url}')

    def fake_verify_get(url, cookie):
        assert '/ajax/statuses/mymblog?' in url
        verified_cookies.append(cookie)
        # 校验发生时磁盘上还不能有新 Cookie 文件
        assert not cookie_path.exists()
        return {'ok': 1, 'data': {'list': []}}

    term_buf = io.StringIO()
    ok = weibo_mod.login(
        qr_png=qr_png,
        terminal_qr=True,
        wait=60,
        poll_interval=0.1,
        cookie_path=cookie_path,
        fetch=fake_fetch,
        verify=lambda c: weibo_mod.verify_cookie(c, get=fake_verify_get),
        log=logs.append,
        sleep=lambda _: None,
        terminal_stream=term_buf,
    )
    assert ok is True
    # 严禁请求非白名单 crossDomainUrlList 条目
    assert all('passport.sina.cn' not in u and 'evil.example' not in u for u in seen_urls)
    assert any(u == 'https://weibo.com/sso/login?ticket=ok1' for u in seen_urls)

    # 二维码 PNG 存在且权限严格 0600；终端也渲染了二维码方块
    assert qr_png.is_file() and qr_png.read_bytes().startswith(b'\x89PNG')
    assert stat.S_IMODE(qr_png.lstat().st_mode) == 0o600
    assert len(term_buf.getvalue().strip()) > 20

    # Cookie 文件权限严格 0600、目录 0700，且与现有 read_cookie / check_private 完全兼容
    assert private_file.check_private(cookie_path) is True
    assert stat.S_IMODE(cookie_path.lstat().st_mode) == 0o600
    assert stat.S_IMODE(cookie_path.parent.lstat().st_mode) == 0o700
    saved = weibo_mod.read_cookie(cookie_path)
    assert saved == f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}; ALF={SYNTH_ALF}'
    assert verified_cookies == [saved]

    # 日志步骤清晰（scanned 只打 1 次，done 只含 key 名不含值），stdout/stderr/logs 零凭据泄漏
    parsed_logs = [json.loads(line) for line in logs]
    assert [entry['step'] for entry in parsed_logs] == ['scan', 'scanned', 'done']
    assert parsed_logs[-1]['saved'] is True
    assert parsed_logs[-1]['cookie_names'] == ['ALF', 'SUB', 'SUBP']
    captured = capsys.readouterr()
    _assert_no_secrets(logs, captured.out, captured.err)


# ---------- 2. 写前校验失败 / 缺 SUB：绝不覆盖已有 Cookie 文件 ----------

@pytest.mark.parametrize('verify_mode,expected_code', [
    ('login_expired', 'login_expired'),
    ('network', 'network'),
    ('missing_list', 'cookie_unverified'),
    ('return_false', 'cookie_unverified'),
])
def test_login_verification_failure_preserves_existing_cookie_untouched(tmp_path, verify_mode, expected_code):
    cookie_path = _seed_old_cookie(tmp_path)
    old_inode = cookie_path.lstat().st_ino
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'
    logs = []

    def fake_fetch(url):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(), {'SUB': SYNTH_SUB, 'SUBP': SYNTH_SUBP}
        raise AssertionError(url)

    def fake_verify(cookie):
        if verify_mode == 'login_expired':
            return weibo_mod.verify_cookie(cookie, get=lambda u, c: (_ for _ in ()).throw(weibo_mod.WeiboError('login_expired')))
        if verify_mode == 'network':
            return weibo_mod.verify_cookie(cookie, get=lambda u, c: (_ for _ in ()).throw(weibo_mod.WeiboError('network')))
        if verify_mode == 'missing_list':
            return weibo_mod.verify_cookie(cookie, get=lambda u, c: {'ok': 1, 'data': {}})
        return False

    with pytest.raises(weibo_mod.WeiboError) as exc:
        weibo_mod.login(
            qr_png=qr_png,
            cookie_path=cookie_path,
            fetch=fake_fetch,
            verify=fake_verify,
            log=logs.append,
            sleep=lambda _: None,
        )
    assert exc.value.code == expected_code
    assert cookie_path.lstat().st_ino == old_inode
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE
    _assert_no_secrets(exc.value, logs)


def test_login_missing_sub_never_overwrites_existing_cookie(tmp_path):
    cookie_path = _seed_old_cookie(tmp_path)
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'

    def fake_fetch(url):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(), {'SUBP': SYNTH_SUBP}  # 缺 SUB
        raise AssertionError(url)

    with pytest.raises(weibo_mod.WeiboError) as exc:
        weibo_mod.login(
            qr_png=qr_png,
            cookie_path=cookie_path,
            fetch=fake_fetch,
            verify=lambda c: pytest.fail('must not verify when SUB is missing'),
            log=lambda _: None,
            sleep=lambda _: None,
        )
    assert exc.value.code == 'cookie_missing_sub'
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE


# ---------- 3. 超时 / 过期 / 取消清晰退出且不改动旧文件 ----------

@pytest.mark.parametrize('retcode,expected_step', [
    (50114004, 'expired'),
    (50114003, 'cancelled'),
    (50114015, 'cancelled'),
])
def test_login_qr_expired_or_cancelled_exits_cleanly(tmp_path, retcode, expected_step):
    cookie_path = _seed_old_cookie(tmp_path)
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'
    logs = []

    def fake_fetch(url):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(retcode), {}
        raise AssertionError(url)

    ok = weibo_mod.login(
        qr_png=qr_png,
        cookie_path=cookie_path,
        fetch=fake_fetch,
        verify=lambda c: pytest.fail('must not verify on expired/cancelled'),
        log=logs.append,
        sleep=lambda _: None,
    )
    assert ok is False
    assert json.loads(logs[-1])['step'] == expected_step
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE
    _assert_no_secrets(logs)


def test_login_poll_timeout_exits_cleanly_without_overwriting(tmp_path):
    cookie_path = _seed_old_cookie(tmp_path)
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'
    logs = []
    now = [0.0]

    def fake_clock():
        return now[0]

    def fake_sleep(sec):
        now[0] += sec

    def fake_fetch(url):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(50114001), {}
        raise AssertionError(url)

    ok = weibo_mod.login(
        qr_png=qr_png,
        wait=6,
        poll_interval=2.0,
        cookie_path=cookie_path,
        fetch=fake_fetch,
        log=logs.append,
        sleep=fake_sleep,
        clock=fake_clock,
    )
    assert ok is False
    assert json.loads(logs[-1])['step'] == 'timeout'
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE
    _assert_no_secrets(logs)


def test_login_recovers_from_transient_network_error_during_poll(tmp_path):
    cookie_path = _priv_dir(tmp_path, 'rebang') / 'weibo-cookie.txt'
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'
    polls = [0]

    def fake_fetch(url):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            polls[0] += 1
            if polls[0] == 1:
                raise weibo_mod.WeiboError('timeout')
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(), {'SUB': SYNTH_SUB}
        raise AssertionError(url)

    ok = weibo_mod.login(
        qr_png=qr_png,
        cookie_path=cookie_path,
        fetch=fake_fetch,
        verify=lambda c: True,
        log=lambda _: None,
        sleep=lambda _: None,
    )
    assert ok is True and polls[0] == 2
    assert weibo_mod.read_cookie(cookie_path) == f'SUB={SYNTH_SUB}'


# ---------- 4. 官方域白名单 & 跨站/内网重定向拦截红队测试 ----------

@pytest.mark.parametrize('good_url', [
    'https://login.sina.com.cn/sso/qrcode/image?entry=weibo&size=180',
    'https://passport.weibo.cn/signin/qrcode/scan?qr=abc',
    'https://passport.weibo.com/wbsso/login?action=login&ticket=1',
    'https://weibo.com/sso/login?ticket=1',
])
def test_validate_login_url_allows_official_https_hosts(good_url):
    assert weibo_mod._validate_login_url(good_url) == good_url


def test_login_allowlist_hosts_are_strictly_bounded():
    assert weibo_mod._LOGIN_ALLOWED_HOSTS == frozenset({
        'login.sina.com.cn',
        'passport.weibo.cn',
        'passport.weibo.com',
        'weibo.com',
    })


@pytest.mark.parametrize('bad_url', [
    'http://login.sina.com.cn/sso/qrcode/image',
    'http://passport.weibo.com/wbsso/login?ticket=1',
    'https://evil.example/sso/login',
    'https://evil-weibo.com/sso/login',
    'https://weibo.com.evil.com/sso/login',
    'https://passport.weibo.com.evil.com/wbsso/login',
    'https://sub.passport.weibo.com/wbsso/login',
    'https://passport.97973.com/sso/crossdomain?action=login',
    'https://passport.krcom.cn/sso/crossdomain?action=login',
    'https://169.254.169.254/latest/meta-data/',
    'https://127.0.0.1/sso/login',
    'https://user:pass@weibo.com/sso/login',
    'https://weibo.com:8443/sso/login',
    'https://weibo.com/sso/login\nInjected: 1',
])
def test_validate_login_url_blocks_non_official_and_unsafe_urls(bad_url):
    with pytest.raises(weibo_mod.WeiboError) as exc:
        weibo_mod._validate_login_url(bad_url)
    assert exc.value.code == 'login_host_blocked'


@pytest.mark.parametrize('redirect_target', [
    'https://evil.example/steal?token=1',
    'http://169.254.169.254/latest/meta-data/',
    'http://127.0.0.1:8080/internal',
    'http://weibo.com/downgrade',
])
def test_login_fetch_blocks_cross_origin_internal_and_downgrade_redirects(redirect_target):
    class RedirectOpener:
        def open(self, req, timeout=0):
            raise urllib.error.HTTPError(
                req.full_url, 302, 'Found',
                {'Location': redirect_target, 'Set-Cookie': f'SUB={SYNTH_SUB}; Path=/'},
                None,
            )

    url_with_secret = f'https://login.sina.com.cn/sso/login.php?alt={SYNTH_ALT}'
    with pytest.raises(weibo_mod.WeiboError) as exc:
        weibo_mod._login_fetch(url_with_secret, opener=RedirectOpener())
    assert exc.value.code == 'redirect_blocked'
    _assert_no_secrets(exc.value)


def test_login_fetch_allows_official_domain_redirect_and_collects_set_cookie():
    class FakeResp:
        def __init__(self, body, headers):
            self._body, self.headers = body, headers

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return self._body

    class MultiHopOpener:
        def __init__(self):
            self.calls = []

        def open(self, req, timeout=0):
            self.calls.append(req.full_url)
            if req.full_url.startswith('https://login.sina.com.cn/'):
                raise urllib.error.HTTPError(
                    req.full_url, 302, 'Found',
                    {'Location': 'https://weibo.com/sso/done', 'Set-Cookie': f'ALF={SYNTH_ALF}; Path=/'},
                    None,
                )
            return FakeResp(b'{"retcode":"0"}', {'Set-Cookie': [f'SUB={SYNTH_SUB}; Path=/', f'SUBP={SYNTH_SUBP}; Path=/']})

    opener = MultiHopOpener()
    body, cookies = weibo_mod._login_fetch('https://login.sina.com.cn/sso/login.php?entry=weibo', opener=opener)
    assert body == '{"retcode":"0"}'
    assert cookies == {'ALF': SYNTH_ALF, 'SUB': SYNTH_SUB, 'SUBP': SYNTH_SUBP}
    assert opener.calls == ['https://login.sina.com.cn/sso/login.php?entry=weibo', 'https://weibo.com/sso/done']


def test_login_rejects_evil_scan_url_and_off_allowlist_only_crossdomain(tmp_path):
    cookie_path = _seed_old_cookie(tmp_path)
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'

    # 场景 A：qrcode/image 里的 data= 企图跳外域
    with pytest.raises(weibo_mod.WeiboError) as exc1:
        weibo_mod.login(
            qr_png=qr_png,
            cookie_path=cookie_path,
            fetch=lambda u: (_qr_image_body(scan_url='https://evil.example/phish?qr=1'), {}),
            log=lambda _: None,
        )
    assert exc1.value.code == 'login_host_blocked'

    # 场景 B：crossDomainUrlList 仅含恶意外域/内网地址且无 SUB → 零外域请求并报 login_host_blocked
    called = []

    def evil_cross_fetch(url):
        called.append(url)
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(cross_urls=['https://evil.example/steal', 'http://169.254.169.254/']), {}
        raise AssertionError(f'must not fetch off-allowlist url: {url}')

    with pytest.raises(weibo_mod.WeiboError) as exc2:
        weibo_mod.login(
            qr_png=qr_png,
            cookie_path=cookie_path,
            fetch=evil_cross_fetch,
            log=lambda _: None,
            sleep=lambda _: None,
        )
    assert exc2.value.code == 'login_host_blocked'
    assert all('evil.example' not in u and '169.254.169.254' not in u for u in called)
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE


def test_write_qr_png_rejects_shared_directory(tmp_path):
    shared = tmp_path / 'shared_dir'
    shared.mkdir(mode=0o755)
    os.chmod(shared, 0o755)
    with pytest.raises(private_file.PrivateFileError) as exc:
        weibo_mod._write_qr_png('https://passport.weibo.cn/signin/qrcode/scan?qr=test', shared / 'qr.png')
    assert exc.value.code == 'directory_mode'


# ---------- 5. CLI main(['login', ...]) 安全边界、清理与 Ctrl+C ----------

def test_cli_login_uses_fixed_cookie_path_cleans_temp_qr_and_never_touches_clipboard(tmp_path, monkeypatch, capsys):
    cookie_path = _priv_dir(tmp_path, 'rebang') / 'weibo-cookie.txt'
    seen = {}

    monkeypatch.setenv('HOME', str(tmp_path / 'ignored-home'))
    monkeypatch.setenv('REBANG_WEIBO_COOKIE', str(tmp_path / 'ignored-env.txt'))
    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: cookie_path)
    monkeypatch.setattr(private_file, 'account_problem', lambda: None)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('login must never touch clipboard/subprocess'))

    def fake_login(**kwargs):
        seen.update(kwargs)
        qr_path = Path(kwargs['qr_png'])
        assert qr_path.parent.is_dir()
        assert stat.S_IMODE(qr_path.parent.lstat().st_mode) == 0o700
        return True

    monkeypatch.setattr(weibo_mod, 'login', fake_login)
    rc = weibo_mod.main(['login', '--wait', '90'])
    assert rc == 0
    assert seen['cookie_path'] == cookie_path
    assert seen['wait'] == 90
    # 自动创建的临时二维码目录退出后已被彻底清理
    assert not Path(seen['qr_png']).parent.exists()


def test_cli_login_keyboard_interrupt_returns_130_without_traceback_or_secret(tmp_path, monkeypatch, capsys):
    cookie_path = _seed_old_cookie(tmp_path)
    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: cookie_path)
    monkeypatch.setattr(private_file, 'account_problem', lambda: None)
    monkeypatch.setattr(weibo_mod, 'login', lambda **kw: (_ for _ in ()).throw(KeyboardInterrupt()))

    rc = weibo_mod.main(['login'])
    assert rc == 130
    out = capsys.readouterr()
    assert json.loads(out.out)['step'] == 'cancelled'
    assert out.err == ''
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE


def test_cli_login_refuses_when_account_problem(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: tmp_path / 'c.txt')
    monkeypatch.setattr(private_file, 'account_problem', lambda: 'run_as_root')
    monkeypatch.setattr(weibo_mod, 'login', lambda **kw: pytest.fail('must not run login as root'))

    rc = weibo_mod.main(['login'])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data == {'step': 'failed', 'error': 'run_as_root'}


def test_cli_login_default_private_parent_dir_ignores_shared_and_symlink_tmpdir(tmp_path, monkeypatch, capsys):
    """回归测试：macOS 默认 TMPDIR 为共享目录（0o777）或含软链时，无 --qr-png 走本人私有父目录（~/.config/rebang/weibo-qr-*）
    成功落盘 0600 二维码，不触碰同级 weibo-cookie.txt，且退出 finally 彻底清理临时目录。"""
    shared_tmp = tmp_path / 'shared_tmp'
    shared_tmp.mkdir(mode=0o777)
    os.chmod(shared_tmp, 0o777)
    symlink_tmp = tmp_path / 'var_symlink'
    symlink_tmp.symlink_to(shared_tmp)

    cookie_path = _seed_old_cookie(tmp_path)
    old_inode = cookie_path.lstat().st_ino

    monkeypatch.setenv('TMPDIR', str(symlink_tmp))
    monkeypatch.setattr(tempfile, 'tempdir', None)

    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: cookie_path)
    monkeypatch.setattr(private_file, 'account_problem', lambda: None)
    monkeypatch.setattr(weibo_mod.time, 'sleep', lambda _: None)

    qr_seen = {}
    wbsso_url = f'https://passport.weibo.com/wbsso/login?action=login&ticket={SYNTH_TICKET}&ssosavestate=1800000000'

    def fake_login_fetch(url, timeout=15):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            # 此时真实 _write_qr_png 已完成：必须落在 cookie_path.parent/weibo-qr-* 下，且 TMPDIR 内零文件
            assert list(shared_tmp.iterdir()) == []
            created = list(cookie_path.parent.glob('weibo-qr-*/weibo-login-qr.png'))
            assert len(created) == 1
            png = created[0]
            assert png.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
            assert stat.S_IMODE(png.lstat().st_mode) == 0o600
            assert stat.S_IMODE(png.parent.lstat().st_mode) == 0o700
            # 二维码落盘阶段绝不能改写同级 weibo-cookie.txt
            assert cookie_path.lstat().st_ino == old_inode
            assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE
            qr_seen['dir'] = png.parent
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(cross_urls=[
                'https://passport.97973.com/sso/crossdomain?skip=1',
                wbsso_url,
                'https://passport.weibo.cn/sso/crossdomain?action=login&savestate=1',
            ]), {
                'SUB': SYNTH_SINA_SUB,
                'SUBP': SYNTH_SINA_SUBP,
            }
        if url == wbsso_url:
            return 'sinaSSOController.doCrossDomainCallBack({"result":true});', {
                'SUB': SYNTH_SUB,
                'SUBP': SYNTH_SUBP,
                'ALF': SYNTH_ALF,
            }
        if 'passport.weibo.cn/sso/crossdomain' in url:
            return 'ok', {'SUB': SYNTH_CN_SUB, 'SUBP': SYNTH_CN_SUBP, 'MLOGIN': '1'}
        raise AssertionError(f'unexpected url: {url}')

    def fake_http_json(url, cookie, timeout=15):
        assert '/ajax/statuses/mymblog' in url
        assert f'SUB={SYNTH_SUB}' in cookie
        assert f'SUBP={SYNTH_SUBP}' in cookie
        assert SYNTH_SINA_SUB not in cookie and SYNTH_CN_SUB not in cookie
        assert 'MLOGIN=' not in cookie
        # 校验尚未通过前同级旧 Cookie 仍原封不动
        assert cookie_path.lstat().st_ino == old_inode
        return {'ok': 1, 'data': {'list': [{'mblogid': 'Q1'}]}}

    monkeypatch.setattr(weibo_mod, '_login_fetch', fake_login_fetch)
    monkeypatch.setattr(weibo_mod, 'http_json', fake_http_json)

    rc = weibo_mod.main(['login', '--poll', '0'])
    assert rc == 0

    out = capsys.readouterr()
    assert out.err == ''
    _assert_no_secrets(out.out, out.err)
    events = [json.loads(line) for line in out.out.strip().splitlines()]
    scan_ev = next(e for e in events if e['step'] == 'scan')
    done_ev = next(e for e in events if e['step'] == 'done')
    assert scan_ev['qr_png'].startswith(str(cookie_path.parent) + '/')
    assert str(shared_tmp) not in scan_ev['qr_png']
    assert str(symlink_tmp) not in scan_ev['qr_png']
    assert done_ev['saved'] is True
    assert done_ev['cookie_file'] == str(cookie_path)

    # Cookie 0600 原子落盘成功，自动创建的临时二维码目录退出时已清理，私有父目录保留 0700
    assert stat.S_IMODE(cookie_path.lstat().st_mode) == 0o600
    assert stat.S_IMODE(cookie_path.parent.lstat().st_mode) == 0o700
    saved = weibo_mod.read_cookie(cookie_path)
    assert saved == f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}; ALF={SYNTH_ALF}'
    assert 'dir' in qr_seen and not qr_seen['dir'].exists()


def test_login_crossdomain_wbsso_takes_precedence_over_sina_and_weibocn_and_blocks_off_allowlist(tmp_path, capsys):
    """核心回归：sso/login.php 下发的 .sina.com.cn SUB 与 passport.weibo.cn 的 .weibo.cn SUB 不得覆盖
    passport.weibo.com/wbsso/login 的 .weibo.com SUB/SUBP；超过 6 条非白名单域名不得挤掉 wbsso/login。"""
    cookie_path = _priv_dir(tmp_path, 'rebang') / 'weibo-cookie.txt'
    qr_png = _priv_dir(tmp_path, 'qr') / 'weibo-qr.png'
    wbsso_url = f'https://passport.weibo.com/wbsso/login?action=login&ticket={SYNTH_TICKET}&ssosavestate=1800000000'
    weibocn_url = 'https://passport.weibo.cn/sso/crossdomain?action=login&savestate=1'
    called = []
    verified = []

    def fake_fetch(url):
        called.append(url)
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(cross_urls=[
                'https://passport.97973.com/sso/crossdomain?a=1',
                'https://passport.krcom.cn/sso/crossdomain?a=2',
                'https://evil.example/steal?a=3',
                'http://passport.weibo.com/wbsso/login?downgrade=1',
                'https://passport.weibo.com.evil.com/wbsso/login?a=5',
                'https://169.254.169.254/latest/meta-data/',
                weibocn_url,
                wbsso_url,  # 排在第 8 位，必须仍被选中并优先请求
            ]), {'SUB': SYNTH_SINA_SUB, 'SUBP': SYNTH_SINA_SUBP, 'SCF': 'SINA_ONLY_SCF'}
        if url == wbsso_url:
            return 'sinaSSOController.doCrossDomainCallBack({"result":true});', {
                'SUB': SYNTH_SUB,
                'SUBP': SYNTH_SUBP,
                'ALF': SYNTH_ALF,
                'SSOLoginState': '1797738629',
            }
        if url == weibocn_url:
            return '{"retcode":20000000}', {
                'SUB': SYNTH_CN_SUB,
                'SUBP': SYNTH_CN_SUBP,
                'MLOGIN': '1',
            }
        raise AssertionError(f'unexpected off-allowlist fetch: {url}')

    def fake_verify_get(url, cookie):
        verified.append(cookie)
        return {'ok': 1, 'data': {'list': [{'mblogid': 'M1'}]}}

    logs = []
    ok = weibo_mod.login(
        qr_png=qr_png,
        cookie_path=cookie_path,
        fetch=fake_fetch,
        verify=lambda c: weibo_mod.verify_cookie(c, get=fake_verify_get),
        log=logs.append,
        sleep=lambda _: None,
    )
    assert ok is True
    # 非白名单域 0 请求，且 passport.weibo.com/wbsso/login 先于 passport.weibo.cn 执行
    assert all(
        bad not in u
        for u in called
        for bad in ('97973.com', 'krcom.cn', 'evil.example', 'evil.com', '169.254.169.254', 'http://passport.weibo.com')
    )
    assert called.index(wbsso_url) < called.index(weibocn_url)

    expected = f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}; ALF={SYNTH_ALF}; SSOLoginState=1797738629'
    assert verified == [expected]
    assert weibo_mod.read_cookie(cookie_path) == expected
    captured = capsys.readouterr()
    _assert_no_secrets(logs, captured.out, captured.err)


def test_login_top_level_ticket_fallback_and_wbsso_redirect_block_leak_nothing(tmp_path, capsys):
    """sso/login.php 仅返回顶层 ticket（无 weibo.com 跨域项）时自动走 passport.weibo.com/wbsso/login；
    且若 wbsso/login 重定向到外域，必须阻断并零凭据泄漏。"""
    cookie_path = _priv_dir(tmp_path, 'rebang') / 'weibo-cookie.txt'
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'
    seen = []

    def fake_fetch(url):
        seen.append(url)
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(cross_urls=[], ticket=SYNTH_TICKET), {'SUB': SYNTH_SINA_SUB}
        if url.startswith('https://passport.weibo.com/wbsso/login?'):
            assert f'ticket={SYNTH_TICKET}' in url
            return '{"result":true}', {'SUB': SYNTH_SUB, 'SUBP': SYNTH_SUBP}
        raise AssertionError(url)

    logs = []
    ok = weibo_mod.login(
        qr_png=qr_png,
        cookie_path=cookie_path,
        fetch=fake_fetch,
        verify=lambda c: c == f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}',
        log=logs.append,
        sleep=lambda _: None,
    )
    assert ok is True
    assert any(u.startswith('https://passport.weibo.com/wbsso/login?') for u in seen)
    assert weibo_mod.read_cookie(cookie_path) == f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}'
    captured = capsys.readouterr()
    _assert_no_secrets(logs, captured.out, captured.err)

    # 红队：passport.weibo.com/wbsso/login 若 302 跳到非白名单域必须拦断且不泄漏 ticket/SUB
    class EvilRedirectOpener:
        def open(self, req, timeout=0):
            raise urllib.error.HTTPError(
                req.full_url, 302, 'Found',
                {'Location': 'https://evil.example/steal', 'Set-Cookie': f'SUB={SYNTH_SUB}; Path=/'},
                None,
            )

    with pytest.raises(weibo_mod.WeiboError) as exc:
        weibo_mod._login_fetch(
            f'https://passport.weibo.com/wbsso/login?action=login&ticket={SYNTH_TICKET}',
            opener=EvilRedirectOpener(),
        )
    assert exc.value.code == 'redirect_blocked'
    _assert_no_secrets(exc.value)


def test_parse_set_cookies_ignores_deleted_and_zero_max_age():
    headers = {
        'Set-Cookie': [
            f'SUB={SYNTH_SUB}; Domain=.weibo.com; Path=/; HttpOnly',
            'SUB=stale_should_drop; Max-Age=0; Path=/',
            'SUBP=deleted; Expires=Thu, 01-Jan-1970 00:00:01 GMT; Path=/',
            f'SUBP={SYNTH_SUBP}; Domain=.weibo.com; Path=/',
            'BAD_NEG=drop_me; Max-Age=-10; Path=/',
        ],
    }
    parsed = weibo_mod._parse_set_cookies(headers)
    assert parsed == {'SUB': SYNTH_SUB, 'SUBP': SYNTH_SUBP}


def test_verify_cookie_sends_xhr_referer_and_subp_headers():
    """验证写前校验通过 http_json 发出完整桌面 Ajax 请求头（X-Requested-With / Referer / SUB+SUBP）。"""
    seen_req = {}

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def geturl(self):
            return 'https://weibo.com/ajax/statuses/mymblog?uid=1560906700&page=1&feature=0'

        def read(self):
            return json.dumps({'ok': 1, 'data': {'list': []}}).encode('utf-8')

    class CaptureOpener:
        def open(self, req, timeout=0):
            seen_req['url'] = req.full_url
            seen_req['headers'] = {k.lower(): v for k, v in req.header_items()}
            return FakeResp()

    cookie = f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}'
    ok = weibo_mod.verify_cookie(cookie, get=lambda u, c: weibo_mod.http_json(u, c, opener=CaptureOpener()))
    assert ok is True
    assert seen_req['headers']['x-requested-with'] == 'XMLHttpRequest'
    assert seen_req['headers']['referer'] == 'https://weibo.com/'
    assert seen_req['headers']['cookie'] == cookie


def test_cli_login_cleans_default_private_qr_dir_and_preserves_cookie_on_failure(tmp_path, monkeypatch, capsys):
    """失败路径回归：写前校验失败时，默认私有父目录下的 weibo-qr-* 子目录必须被 finally 清理，同级 weibo-cookie.txt 零改动。"""
    cookie_path = _seed_old_cookie(tmp_path)
    old_inode = cookie_path.lstat().st_ino
    seen_dir = {}

    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: cookie_path)
    monkeypatch.setattr(private_file, 'account_problem', lambda: None)
    monkeypatch.setattr(weibo_mod.time, 'sleep', lambda _: None)

    def fake_login_fetch(url, timeout=15):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            dirs = list(cookie_path.parent.glob('weibo-qr-*'))
            assert len(dirs) == 1
            seen_dir['path'] = dirs[0]
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(), {'SUB': SYNTH_SINA_SUB, 'SUBP': SYNTH_SINA_SUBP}
        raise AssertionError(url)

    def fake_http_json(url, cookie, timeout=15):
        raise weibo_mod.WeiboError('login_expired')

    monkeypatch.setattr(weibo_mod, '_login_fetch', fake_login_fetch)
    monkeypatch.setattr(weibo_mod, 'http_json', fake_http_json)

    rc = weibo_mod.main(['login', '--poll', '0'])
    assert rc == 1
    out = capsys.readouterr()
    assert out.err == ''
    _assert_no_secrets(out.out, out.err)
    assert json.loads(out.out.strip().splitlines()[-1]) == {'step': 'failed', 'error': 'login_expired'}
    assert 'path' in seen_dir and not seen_dir['path'].exists()
    assert cookie_path.lstat().st_ino == old_inode
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE


def test_cli_login_explicit_shared_dir_qr_png_is_still_rejected(tmp_path, monkeypatch, capsys):
    """安全护栏回归：用户显式传入共享目录 --qr-png 绝不放宽校验，拒绝落盘且不动旧 Cookie。"""
    shared_dir = tmp_path / 'shared_qr'
    shared_dir.mkdir(mode=0o755)
    os.chmod(shared_dir, 0o755)
    cookie_path = _seed_old_cookie(tmp_path)
    old_inode = cookie_path.lstat().st_ino

    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: cookie_path)
    monkeypatch.setattr(private_file, 'account_problem', lambda: None)

    def fake_login_fetch(url, timeout=15):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        raise AssertionError(url)

    monkeypatch.setattr(weibo_mod, '_login_fetch', fake_login_fetch)

    rc = weibo_mod.main(['login', '--qr-png', str(shared_dir / 'qr.png'), '--poll', '0'])
    assert rc == 1
    out = capsys.readouterr()
    assert out.err == ''
    _assert_no_secrets(out.out, out.err)
    assert json.loads(out.out) == {'step': 'failed', 'error': 'directory_mode'}
    assert not (shared_dir / 'qr.png').exists()
    assert cookie_path.lstat().st_ino == old_inode
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE


def test_cli_login_explicit_symlink_qr_png_is_still_rejected(tmp_path, monkeypatch, capsys):
    """安全护栏回归：用户显式传入含软链的 --qr-png 绝不做 realpath，必须被 open_private_dir 拒绝且不动旧 Cookie。"""
    real_dir = _priv_dir(tmp_path, 'real_qr')
    link_dir = tmp_path / 'link_qr'
    link_dir.symlink_to(real_dir)
    cookie_path = _seed_old_cookie(tmp_path)

    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: cookie_path)
    monkeypatch.setattr(private_file, 'account_problem', lambda: None)

    def fake_login_fetch(url, timeout=15):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        raise AssertionError(f'should fail while writing qr_png, unexpected url: {url}')

    monkeypatch.setattr(weibo_mod, '_login_fetch', fake_login_fetch)

    rc = weibo_mod.main(['login', '--qr-png', str(link_dir / 'qr.png'), '--poll', '0'])
    assert rc == 1
    out = capsys.readouterr()
    assert out.err == ''
    _assert_no_secrets(out.out, out.err)
    assert json.loads(out.out) == {'step': 'failed', 'error': 'unreadable'}
    assert not (real_dir / 'qr.png').exists()
    assert weibo_mod.read_cookie(cookie_path) == OLD_COOKIE


def test_cli_login_bootstraps_missing_private_parent_dir_and_cleans_qr_subdir(tmp_path, monkeypatch, capsys):
    """首次运行且 ~/.config/rebang 尚不存在时：自动创建 0700 私有父目录与 0700 临时子目录，取消后清理子目录且不生成 Cookie 文件。"""
    cookie_path = tmp_path / 'fresh_home' / '.config' / 'rebang' / 'weibo-cookie.txt'
    monkeypatch.setattr(weibo_mod, 'fixed_cookie_path', lambda: cookie_path)
    monkeypatch.setattr(private_file, 'account_problem', lambda: None)
    monkeypatch.setattr(weibo_mod.time, 'sleep', lambda _: None)

    seen_dir = {}

    def fake_login_fetch(url, timeout=15):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            dirs = list(cookie_path.parent.glob('weibo-qr-*'))
            assert len(dirs) == 1
            seen_dir['path'] = dirs[0]
            assert stat.S_IMODE(cookie_path.parent.lstat().st_mode) == 0o700
            assert stat.S_IMODE(dirs[0].lstat().st_mode) == 0o700
            return _check_body(50114003), {}
        raise AssertionError(url)

    monkeypatch.setattr(weibo_mod, '_login_fetch', fake_login_fetch)

    rc = weibo_mod.main(['login', '--poll', '0'])
    assert rc == 1
    out = capsys.readouterr()
    assert out.err == ''
    _assert_no_secrets(out.out, out.err)
    assert 'path' in seen_dir and not seen_dir['path'].exists()
    assert not cookie_path.exists()
    assert stat.S_IMODE(cookie_path.parent.lstat().st_mode) == 0o700


def test_login_ignores_secondary_weibocn_transient_error_after_wbsso_succeeds(tmp_path):
    """passport.weibo.com/wbsso/login 已成功拿到 .weibo.com SUB/SUBP 后，次要域 passport.weibo.cn 瞬时网络抖动不得拖垮登录；
    但若次要域触发 redirect_blocked 安全拦截，仍必须立即中止。"""
    cookie_path = _priv_dir(tmp_path, 'rebang') / 'weibo-cookie.txt'
    qr_png = _priv_dir(tmp_path, 'qr') / 'qr.png'
    wbsso_url = f'https://passport.weibo.com/wbsso/login?action=login&ticket={SYNTH_TICKET}'
    weibocn_url = 'https://passport.weibo.cn/sso/crossdomain?action=login'

    def transient_fetch(url):
        if '/sso/qrcode/image' in url:
            return _qr_image_body(), {}
        if '/sso/qrcode/check' in url:
            return _check_body(20000000, alt=SYNTH_ALT), {}
        if '/sso/login.php' in url:
            return _sso_body(cross_urls=[weibocn_url, wbsso_url]), {'SUB': SYNTH_SINA_SUB}
        if url == wbsso_url:
            return '{"result":true}', {'SUB': SYNTH_SUB, 'SUBP': SYNTH_SUBP}
        if url == weibocn_url:
            raise weibo_mod.WeiboError('timeout')
        raise AssertionError(url)

    ok = weibo_mod.login(
        qr_png=qr_png,
        cookie_path=cookie_path,
        fetch=transient_fetch,
        verify=lambda c: c == f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}',
        log=lambda _: None,
        sleep=lambda _: None,
    )
    assert ok is True
    assert weibo_mod.read_cookie(cookie_path) == f'SUB={SYNTH_SUB}; SUBP={SYNTH_SUBP}'

    # 安全拦截（redirect_blocked）绝不可吞掉
    cookie_path2 = _priv_dir(tmp_path, 'rebang2') / 'weibo-cookie.txt'

    def redirect_fetch(url):
        if url == weibocn_url:
            raise weibo_mod.WeiboError('redirect_blocked')
        return transient_fetch(url)

    with pytest.raises(weibo_mod.WeiboError) as exc:
        weibo_mod.login(
            qr_png=qr_png,
            cookie_path=cookie_path2,
            fetch=redirect_fetch,
            verify=lambda c: True,
            log=lambda _: None,
            sleep=lambda _: None,
        )
    assert exc.value.code == 'redirect_blocked'
    assert not cookie_path2.exists()
