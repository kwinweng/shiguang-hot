"""微信读书（weread.qq.com 网页版）读公众号文章列表：5 个没有公开订阅的公众号走这里。

登录：微信读书网页版自己的扫码登录（不经第三方中转）。
  python3 -m rebang.bloggers.weread login --session <会话路径> [--qr-png <私有目录里的 png>] [--wait 600]
    1. GET  /api/auth/getLoginUid            → uid
    2. 二维码内容 = https://weread.qq.com/web/confirm?uid=<uid>（用微信扫，或在微信里打开这个链接）
    3. GET  /api/auth/getLoginInfo?uid=…    长轮询，扫码确认后返回 webLoginVid + accessToken
    4. 存成会话文件（默认 ~/.config/rebang/weread-session.json，权限 0600，仓库外），写 vid/skey、续期令牌 rt（登录回包 Set-Cookie 的 wr_rt，退而求其次回包的 refreshToken，有才写）和时间。
     登录成功那行 JSON 带 renewal 诊断：只有 key 名、有无、来源和长度区间，不含值；status 输出 renewable 表示文件里有没有 rt。
续期：网页会话约 1.5–2 小时被服务端过期。每轮采集前 refresh_session 调一次 POST /web/login/renewal（Cookie 带 wr_rt），
  拿到新 wr_skey 就原子回写同一个会话文件；失败照旧用原会话，到期照旧记 login_expired。没有 rt 的旧文件不续期、照旧可用。
  需要验证码（NEED_OTP）时命令会提示，用 `login --uid <同一个 uid> --otp <手机上显示的码>` 接着等。

读取：优先 GET /web/mp/articles?bookId=MP_WXS_…&offset=0（列表）。2026-11-16 实测新鲜会话上这个接口仍回 -2041（不是登录失效，/api/userInfo 与 /api/mp/cover 都正常），所以失败时改走 /api/mp/cover（最新一篇：标题、封面、reviewId）再读 /web/mp/content 补发布时间和原文链接。
bookId 优先用 bloggers.json 的 `book_id`（由公众号公开 __biz Base64 解码得到 MP_WXS_<数字>，并用 cover 返回的名字核对过）。没写才登录后用站内搜索；网页搜索经常搜不到公众号本身。
Cookie 只通过 curl 的标准输入配置传给 curl（不进命令行参数、不进日志），任何输出都不打印会话内容。
curl 不跟任何跳转：任何 3xx 都当这次请求失败（跳去登录页记 login_expired，其它记 redirect_blocked）。
写进 curl 配置的 URL 只能是 https://weread.qq.com/ 下由代码拼出的地址（只含安全字符，否则 bad_url，不发请求），并加 globoff。
任何非 2xx（含 401/403）都当失败，401/403 记 login_expired；回包里非 0 的 errCode 也当失败。
会话文件用 rebang/private_file.py 安全打开和原子写入（不跟软链接、只本人可用、无 ACL、单一硬链接）。
错误码：-2010 没登录 / -2012 登录超时 → login_expired，站上保留旧内容。-2041 在列表接口上当「这次列表不可用」处理，改走 cover，不把整次登录判死。
"""
import argparse
import base64
import html as html_lib
import json
import re
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from .. import private_file
from bs4 import BeautifulSoup

from .common import (BODY_CHARS, blocks_text, clip, detect_lang, html_blocks, iso, normalize_overlong_title,
                     normalize_text, source_id, summary_of)

BASE = 'https://weread.qq.com'
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36'
DEFAULT_SESSION = Path(os.environ.get('REBANG_WEREAD_SESSION')
                       or Path(private_file.default_home()) / '.config' / 'rebang' / 'weread-session.json')
BOOKS_CACHE = Path(__file__).resolve().parents[2] / 'var' / 'rebang' / 'cache' / 'weread-books.json'
LOGIN_ERRORS = {-2010, -2012}  # -2041 在列表接口上常见，不一定是登录失效
# vid/skey 会写进 curl 配置的引号里：只收不会改变配置语义的字符。
_TOKEN = re.compile(r'[A-Za-z0-9_.+/=:-]{1,512}')
# 续期令牌 wr_rt 的常见形状带 @ ~ %（如 web@…~…_WL 或其 URL 编码），比 vid/skey 宽：只多收这三个
# 既是合法 cookie 字符、又不改变 curl 配置语义的字符（仍没有引号、反斜杠、空白、分号、逗号）。
_RT = re.compile(r'[A-Za-z0-9_.+/=:@~%-]{1,2048}')


def _rt_ok(value):
    return isinstance(value, str) and bool(_RT.fullmatch(value))


def _len_bucket(value):
    """只给长度区间，不给值。"""
    if not isinstance(value, str):
        return None
    n = len(value)
    return '0' if n == 0 else '1-64' if n <= 64 else '65-256' if n <= 256 else '257-2048' if n <= 2048 else '>2048'
# 能写进 curl 配置的 URL：固定站点 + 路径/查询里只有 urlencode/quote 会产出的字符（没有引号、空白、反斜杠、@、#）。
_SAFE_URL = re.compile(r'https://weread\.qq\.com/[A-Za-z0-9/_.~%?=&+-]*')
AUTH_FAILED = ('401', '403')


class WereadError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------- 会话 ----------

def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def load_session(path=DEFAULT_SESSION):
    """安全打开（见 rebang/private_file.py）并校验：必须是 JSON 对象，vid/skey 是非空的安全字符串。
    任何不合格（权限、软链接、`[]`、`null`、缺字段……）都只抛 WereadError，编排层当作未配置。
    续期令牌 rt 可选：旧格式文件没有它照旧可用（到期就报失效）；rt 不是安全字符串就当没有，不报错。"""
    try:
        data = json.loads(private_file.read_private(path))
    except private_file.PrivateFileError:
        raise WereadError('session_unsafe') from None
    except (OSError, ValueError, TypeError, RecursionError):
        raise WereadError('session_invalid') from None
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and _TOKEN.fullmatch(data[k])
                                             for k in ('vid', 'skey')):
        raise WereadError('session_incomplete')
    if 'rt' in data and not _rt_ok(data['rt']):
        data.pop('rt')
    return data


def save_session(vid, skey, path=DEFAULT_SESSION, rt=None, saved_at=None, renewed_at=None):
    """独占创建同目录随机名 0600 临时文件，写完 fsync 再原子改名；目录链有软链接或共享权限就拒绝。
    rt（登录回包 Set-Cookie 的 wr_rt 或回包的 refreshToken）合格才写；不合格就只存 vid/skey（等同旧格式，不报错）。"""
    vid, skey = str(vid), str(skey)
    if not (_TOKEN.fullmatch(vid) and _TOKEN.fullmatch(skey)):
        raise WereadError('session_incomplete')
    record = {'vid': vid, 'skey': skey, 'saved_at': saved_at if isinstance(saved_at, str) else _now_iso()}
    if _rt_ok(rt):
        record['rt'] = rt
    if isinstance(renewed_at, str):
        record['renewed_at'] = renewed_at
    try:
        private_file.write_private(path, json.dumps(record))
    except private_file.PrivateFileError as exc:
        raise WereadError(f'session_save_{exc.code}') from None


# ---------- HTTP（curl；Cookie 走标准输入） ----------

def _looks_like_login(location):
    return 'login' in location.lower()


def _curl(url, session, timeout, accept, extra=(), run=None, with_rt=False):
    """一次请求，curl 不跟跳转（不开 location，加 globoff 关掉 URL 展开）。返回 (body, http_code, 跳转目标)。
    URL 不是固定站点下的安全地址就不发请求。续期令牌 wr_rt 只在续期请求（with_rt）里带。"""
    if not isinstance(url, str) or not _SAFE_URL.fullmatch(url):
        raise WereadError('bad_url')
    config = [f'url = "{url}"', 'globoff', f'user-agent = "{UA}"', f'header = "Accept: {accept}"',
              f'header = "Referer: {BASE}/"', f'max-time = {int(timeout)}', 'silent', 'proto = "=https"', *extra]
    if session:
        for key in ('vid', 'skey'):
            if not (isinstance(session.get(key), str) and _TOKEN.fullmatch(session[key])):
                raise WereadError('session_incomplete')     # 不合格的值绝不写进 curl 配置
        if with_rt and not _rt_ok(session.get('rt')):
            raise WereadError('session_incomplete')
        cookie = f'wr_vid={session["vid"]}; wr_skey={session["skey"]}'
        if with_rt:
            cookie += f'; wr_rt={session["rt"]}'
        config.append(f'cookie = "{cookie}"')
    try:
        r = (run or subprocess.run)(['curl', '-q', '-K', '-', '-w', '\n%{http_code} %{redirect_url}'],
                                    input='\n'.join(config) + '\n', capture_output=True, text=True,
                                    encoding='utf-8', errors='strict', timeout=timeout + 15)
    except subprocess.TimeoutExpired:
        raise WereadError('timeout') from None
    except OSError:
        raise WereadError('network') from None
    except UnicodeDecodeError:
        raise WereadError('bad_encoding') from None
    if r.returncode == 28:
        raise WereadError('timeout')
    if r.returncode:
        raise WereadError('network')
    body, _, tail = r.stdout.rpartition('\n')
    code, _, location = tail.partition(' ')
    return body, code, location.strip()


def _parse_err_code(value):
    if isinstance(value, bool):
        return 'api_error'
    if isinstance(value, int):
        num = value
    elif isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r'[+-]?\d{1,18}', text):
            num = int(text)
        else:
            return 'api_error'
    else:
        return 'api_error'
    if num == 0:
        return None
    if num in LOGIN_ERRORS:
        return 'login_expired'
    return f'api_{num}'


def _check_api_error(data):
    """检查顶层与嵌套 data 里的 errCode/errcode（含整数与数字字符串）；bool 一律按 api_error。"""
    if not isinstance(data, dict):
        return
    nested = data.get('data') if isinstance(data.get('data'), dict) else None
    for container in (data, nested):
        if not container:
            continue
        for key in ('errCode', 'errcode'):
            if key in container and container[key] is not None:
                code = _parse_err_code(container[key])
                if code:
                    raise WereadError(code)


def _fetch(url, session, timeout, accept, extra=(), run=None, with_rt=False):
    """只认 2xx。任何 3xx 都不跟（登录页跳转 = 会话失效），401/403 = 会话失效，其它非 2xx = http_<码>。"""
    body, code, location = _curl(url, session, timeout, accept, extra, run=run, with_rt=with_rt)
    if code.startswith('3'):
        raise WereadError('login_expired' if _looks_like_login(location) else 'redirect_blocked')
    if code in AUTH_FAILED:
        raise WereadError('login_expired')
    if not (len(code) == 3 and code.startswith('2') and code.isdigit()):
        raise WereadError(f'http_{code}' if code.isdigit() else 'http_unknown')
    return body, code


def http_json(url, session=None, timeout=25, run=None):
    body, code = _fetch(url, session, timeout, 'application/json, text/plain, */*', run=run)
    try:
        data = json.loads(body) if body.strip() else {}
    except (ValueError, RecursionError):
        raise WereadError(f'http_{code}_not_json') from None
    if not isinstance(data, dict):
        raise WereadError(f'http_{code}_not_object')
    _check_api_error(data)
    return data


def http_json_cookies(url, session=None, timeout=25, run=None):
    """和 http_json 一样，但同时返回响应 Set-Cookie 的 {name: value}（登录长轮询用：续期令牌可能只在 httpOnly 的 wr_rt 里）。"""
    raw, code = _fetch(url, session, timeout, 'application/json, text/plain, */*', ('include',), run=run)
    headers, body = _split_head(raw)
    try:
        data = json.loads(body) if body.strip() else {}
    except (ValueError, RecursionError):
        raise WereadError(f'http_{code}_not_json') from None
    if not isinstance(data, dict):
        raise WereadError(f'http_{code}_not_object')
    _check_api_error(data)
    return data, _set_cookies(headers)


http_json.with_cookies = http_json_cookies   # login 用默认 getter 时顺带拿响应头；测试替身没有这个属性就只拿回包


def confirm_user(session, get=None):
    """/api/userInfo 明确回了本人的 userVid 才算有效；其它任何回包都抛 user_unconfirmed（网络等错误照原码抛）。"""
    info = (get or http_json)(f'{BASE}/api/userInfo?' + urlencode({'userVid': session['vid']}), session=session)
    if not isinstance(info, dict) or str(info.get('userVid', '')) != session['vid']:
        raise WereadError('user_unconfirmed')
    return True


def http_text(url, session=None, timeout=40, run=None):
    """正文页可达数 MB，请求压缩减少传输超时；Cookie 仍走标准输入，不打印。
    若 200 正文实际是 JSON 错误回包，复用同一套 errCode 检查。"""
    body, _ = _fetch(url, session, timeout, 'text/html,application/xhtml+xml', extra=('compressed',), run=run)
    if body.lstrip().startswith('{'):
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            data = None
        if isinstance(data, dict):
            _check_api_error(data)
    return body


# ---------- 续期 ----------

RENEW_URL = f'{BASE}/web/login/renewal'
RENEW_BODY = '{"rq":"%2Fweb%2Fbook%2Fread"}'
RENEW_FRESH_SECONDS = 600     # 别的轮刚续过（10 分钟内）就直接用它写回的会话，不重复续
RENEW_LOCK_WAIT = 30


def _split_head(raw):
    """curl include 模式的输出 → (响应头行列表, 正文)。跳过 1xx 中间响应；没有响应头就当续期失败。"""
    rest = raw
    while rest.startswith('HTTP/'):
        for sep in ('\r\n\r\n', '\n\n'):
            if sep in rest:
                head, _, rest = rest.partition(sep)
                break
        else:
            head, rest = rest, ''
        lines = head.replace('\r\n', '\n').split('\n')
        status = lines[0].split()
        if len(status) > 1 and status[1].startswith('1'):
            continue
        return lines[1:], rest
    raise WereadError('no_headers')


def _set_cookies(lines):
    """Set-Cookie 里的 name=value（只取第一个分号前）。同名多次以最后一次为准。不打印任何值。"""
    out = {}
    for line in lines:
        name, sep, value = line.partition(':')
        if sep and name.strip().lower() == 'set-cookie':
            pair = value.strip().split(';', 1)[0]
            key, eq, val = pair.partition('=')
            if eq:
                out[key.strip()] = val.strip()
    return out


def renew_session(session, run=None, timeout=25):
    """调网页端续期接口：POST /web/login/renewal，Cookie 带 wr_vid/wr_skey/wr_rt（只走标准输入）。
    成功 = 回包没有非 0 errCode，且 Set-Cookie（或回包 accessToken）给了合格的新 wr_skey；wr_rt 有新值就一并换。
    返回新会话 dict（不落盘）；任何失败抛 WereadError，调用方照旧用原会话。"""
    if not (isinstance(session, dict) and _rt_ok(session.get('rt'))):
        raise WereadError('renew_no_rt')
    escaped = RENEW_BODY.replace('\\', '\\\\').replace('"', '\\"')
    extra = ('include', 'request = "POST"', 'header = "Content-Type: application/json;charset=UTF-8"',
             f'data-raw = "{escaped}"')
    raw, _ = _fetch(RENEW_URL, session, timeout, 'application/json, text/plain, */*', extra, run=run, with_rt=True)
    headers, body = _split_head(raw)
    data = None
    if body.strip():
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            data = None
    if isinstance(data, dict):
        _check_api_error(data)
    cookies = _set_cookies(headers)
    skey = cookies.get('wr_skey') or (data.get('accessToken') if isinstance(data, dict) else None)
    if not (isinstance(skey, str) and _TOKEN.fullmatch(skey)):
        raise WereadError('renew_no_token')
    vid = cookies.get('wr_vid') or session['vid']
    if vid != session['vid']:
        raise WereadError('renew_other_user')
    rt = cookies.get('wr_rt') or (data.get('refreshToken') if isinstance(data, dict) else None)
    if not _rt_ok(rt):
        rt = session['rt']
    return {**session, 'skey': skey, 'rt': rt}


def _recent(stamp, now, seconds):
    try:
        when = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    if when.tzinfo is None:
        return False
    return 0 <= (now - when).total_seconds() < seconds


def _lock_dir(fd, wait, sleep, clock):
    import fcntl
    deadline = clock() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if clock() >= deadline:
                return False
            sleep(0.2)
        except OSError:
            return False


def refresh_session(path=DEFAULT_SESSION, session=None, renew=None, now=None, fresh=RENEW_FRESH_SECONDS,
                    wait=RENEW_LOCK_WAIT, sleep=time.sleep, clock=time.monotonic, verify=None):
    """采集前续期一次，永不抛错，返回 (这一轮用的会话, 状态码)。状态码只含短代码，不含任何会话内容：
      no_rt         旧格式文件（没有续期令牌）：照旧用原会话，到期就报失效
      fresh         别的轮 fresh 秒内刚续过：直接用它写回的会话
      renewed       续期成功并原子回写（0600、同目录临时文件改名，见 private_file.write_private）
      renewed_unsaved  续期成功但回写失败：这一轮用新会话，文件保持原样（不留半截文件）
      renew_unverified 续期给了新 skey，但用它调 /api/userInfo 没确认是本人：不回写，照旧用原会话
    verify（默认 confirm_user）在回写前用新会话校验；抛任何错都算无效。
      renew_<码>    续期失败（网络、接口错误、没给新令牌……）或锁/重读失败：照旧用原会话
    并发：对会话所在私有目录加 flock 排他锁，锁内重读文件再决定续不续，两轮不会拿同一个旧令牌各续各的、互相覆盖。"""
    if session is None:
        try:
            session = load_session(path)
        except WereadError as exc:
            return None, exc.code
    if not session.get('rt'):
        return session, 'no_rt'
    now = now or datetime.now(timezone.utc)
    try:
        folder = private_file.open_private_dir(Path(path).parent)
    except private_file.PrivateFileError:
        return session, 'renew_lock_unsafe'
    try:
        if not _lock_dir(folder, wait, sleep, clock):
            return session, 'renew_lock_busy'
        try:
            current = load_session(path)
        except WereadError:
            return session, 'renew_reread_failed'
        if current.get('rt') and _recent(current.get('renewed_at'), now, fresh):
            return current, 'fresh'
        if not current.get('rt'):
            return current, 'no_rt'
        try:
            new = (renew or renew_session)(current)
        except WereadError as exc:
            code = exc.code if exc.code.startswith('renew_') else f'renew_{exc.code}'
            return current, code
        except Exception:
            return current, 'renew_failed'
        if not (isinstance(new, dict) and all(isinstance(new.get(k), str) and _TOKEN.fullmatch(new[k])
                                              for k in ('vid', 'skey'))) or new['vid'] != current['vid']:
            return current, 'renew_failed'
        try:
            (verify or confirm_user)(new)     # 新 skey 先过 /api/userInfo，无效就保留旧 skey
        except Exception:
            return current, 'renew_unverified'
        try:
            save_session(new['vid'], new['skey'], path, rt=new.get('rt'), saved_at=current.get('saved_at'),
                         renewed_at=now.isoformat(timespec='seconds'))
        except WereadError:
            return new, 'renewed_unsaved'
        return new, 'renewed'
    finally:
        os.close(folder)    # 关描述符即释放 flock


# ---------- 登录 ----------

def confirm_url(uid):
    return f'{BASE}/web/confirm?uid={quote(uid)}'


def write_qr(text, png_path):
    """有 segno 就出二维码图；没有返回 False，调用方只给链接。"""
    try:
        import segno
    except ImportError:
        return False
    segno.make(text, error='m').save(str(png_path), scale=10, border=3)
    return True


def _log(line):
    print(line, flush=True)     # 输出常被重定向到文件，不 flush 的话二维码链接要等进程退出才看得到


RT_SOURCES = (('cookie', 'wr_rt'), ('body', 'refreshToken'))


def _pick_rt(cookies, info):
    """续期令牌：先认登录回包 Set-Cookie 的 wr_rt（网页版扫码流程前端从不读回包里的 refreshToken，
    令牌若有只会由服务端以 httpOnly cookie 下发），再认回包 refreshToken。返回 (值或 None, 来源, 被拒的来源列表)。"""
    rejected = []
    for source, key in RT_SOURCES:
        value = (cookies if source == 'cookie' else info).get(key)
        if value is None or value == '':
            continue
        if _rt_ok(value):
            return value, source, rejected
        rejected.append(source)
    return None, None, rejected


def _login_diag(info, cookies, rt, source, rejected):
    """登录成功时打印的续期诊断：只有 key 名、有无、来源和长度区间，绝不含任何值。"""
    candidates = {'cookie': cookies.get('wr_rt'), 'body': info.get('refreshToken')}
    return {'rt': 'saved' if rt else ('rejected' if rejected else 'missing'), 'source': source,
            'rejected': rejected, 'info_keys': sorted(str(k) for k in info),
            'cookie_names': sorted(str(k) for k in cookies),
            'rt_len': {name: _len_bucket(value) for name, value in candidates.items() if value is not None}}


def login(qr_png=None, wait=600, uid=None, otp='', session_path=DEFAULT_SESSION, get=http_json, log=_log, clock=time.monotonic):
    """扫码登录。getLoginInfo 是长轮询，约 56 秒回一次 {logicCode: LOGIN_TIMEOUT, canRetry: true}：这只是这一轮等完了，
    同一个二维码仍然有效，用同一个 uid 接着轮询，直到 wait 秒用完（2026-11-16 前两次扫码失败就是把它当成过期退出了）。
    只有服务端回 LOGIN_TIMEOUT 且没有 canRetry 时才换新二维码（覆盖同一个 PNG、打印 refreshed）。带 --otp 重试时不换。"""
    fixed = bool(uid)

    def new_qr(step):
        nonlocal uid
        uid = (get(f'{BASE}/api/auth/getLoginUid') or {}).get('uid')
        if not uid:
            raise WereadError('no_uid')
        url = confirm_url(uid)
        made = write_qr(url, qr_png) if qr_png else False
        log(json.dumps({'step': step, 'uid': uid, 'confirm_url': url, 'qr_png': str(qr_png) if made else None,
                        'how': '二维码约 1 分钟就失效：用微信扫二维码（或在微信里打开 confirm_url），在手机上点确认登录'}, ensure_ascii=False))

    if fixed:
        log(json.dumps({'step': 'otp', 'uid': uid}, ensure_ascii=False))
    else:
        new_qr('scan')
    with_cookies = getattr(get, 'with_cookies', None)
    deadline = clock() + wait
    while clock() < deadline:
        url = f'{BASE}/api/auth/getLoginInfo?' + urlencode({'uid': uid, 'otp': otp})
        try:
            info, cookies = with_cookies(url, timeout=65) if with_cookies else (get(url, timeout=65), {})
        except WereadError as exc:
            if exc.code in ('network', 'timeout'):
                continue      # 长轮询超时：接着等
            raise
        if info.get('accessToken') and info.get('webLoginVid'):
            rt, source, rejected = _pick_rt(cookies, info)
            save_session(info['webLoginVid'], info['accessToken'], session_path, rt=rt)
            log(json.dumps({'step': 'done', 'session': str(session_path),
                            'renewal': _login_diag(info, cookies, rt, source, rejected)}, ensure_ascii=False))
            return True
        code = info.get('logicCode')
        if code == 'NEED_OTP':
            log(json.dumps({'step': 'need_otp', 'uid': uid,
                            'how': f'手机上会显示验证码；拿到后运行 login --uid {uid} --otp <验证码>'}, ensure_ascii=False))
            return False
        if code == 'LOGIN_TIMEOUT' and info.get('canRetry'):
            continue          # 长轮询约 56 秒回一次 {LOGIN_TIMEOUT, canRetry:true}：同一个二维码仍有效，接着等
        if code == 'LOGIN_TIMEOUT' and not fixed and clock() < deadline:
            new_qr('refreshed')   # 服务端说不能再等这个码了，才换新码
            continue
        if code in ('LOGIN_TIMEOUT', 'OTP_EXPIRED'):
            log(json.dumps({'step': 'expired', 'how': '二维码过期了，重新运行 login 生成新的'}, ensure_ascii=False))
            return False
        if code == 'OTP_NOT_MATCH':
            log(json.dumps({'step': 'otp_wrong'}, ensure_ascii=False))
            return False
    log(json.dumps({'step': 'timeout', 'how': '等太久没扫，重新运行 login'}, ensure_ascii=False))
    return False


# ---------- 公众号 bookId 与文章 ----------

def _find_mp_books(node, out):
    if isinstance(node, dict):
        bid = node.get('bookId')
        if isinstance(bid, str) and bid.startswith('MP_WXS_'):
            out.append({'book_id': bid, 'title': str(node.get('title') or node.get('name') or ''),
                        'cover': node.get('cover') or ''})
        for v in node.values():
            _find_mp_books(v, out)
    elif isinstance(node, list):
        for v in node:
            _find_mp_books(v, out)
    return out


def _norm(name):
    return ''.join(str(name).lower().split())


def resolve_book_id(account, session, get=http_json, cache=None):
    if account.get('book_id'):
        return account['book_id']
    cache = cache if cache is not None else {}
    if cache.get(account['handle']):
        return cache[account['handle']]
    data = get(f'{BASE}/api/store/search?' + urlencode({'keyword': account['handle'], 'count': 20}), session=session)
    want = _norm(account['handle'])
    for book in _find_mp_books(data, []):
        if _norm(book['title']) == want:
            cache[account['handle']] = book['book_id']
            return book['book_id']
    raise WereadError('book_not_found')


def short_url(review_id):
    """reviewId 形如 MP_WXS_<id>_<token>，token 就是 mp.weixin.qq.com/s/ 短链。"""
    token = str(review_id or '').rsplit('_', 1)[-1]
    return f'https://mp.weixin.qq.com/s/{token}' if token else ''


def cover_row(data):
    """/api/mp/cover 回包 → article_rows 同形，发布时间要另读正文页。"""
    rid = data.get('reviewId')
    title = str(data.get('title') or '').strip()
    if not rid or not title:
        return None
    pic = data.get('pic') if str(data.get('pic') or '').startswith('http') else ''
    avatar = data.get('avatar') if str(data.get('avatar') or '').startswith('http') else ''
    return {'review_id': rid, 'title': title, 'published': None, 'cover': pic, 'summary': '',
            'url': short_url(rid), 'avatar': avatar, 'display_name': str(data.get('name') or '').strip()}


def content_meta(html):
    """从 /web/mp/content 的 HTML 里取发布时间（unix 秒）和原文链接。没有时间就返回 published=None。"""
    out = {'published': None, 'url': ''}
    if not html:
        return out
    m = re.search(r'property="og:url" content="([^"]+)"', html) or re.search(r'og:url" content="([^"]+)"', html)
    if m:
        out['url'] = (m.group(1).replace('&amp;', '&').split('#')[0])
    for pat in (r"ori_create_time:\s*'(\d+)'", r"create_timestamp:\s*'(\d+)'",
                r'"publish_time"\s*:\s*(\d+)', r'publish_time%22%3A(\d+)', r'\bct\s*=\s*"(\d+)"'):
        m = re.search(pat, html)
        if m:
            out['published'] = int(m.group(1))
            break
    if out['published'] is None:
        m = re.search(r"create_time:\s*'(\d{4}-\d{2}-\d{2} \d{2}:\d{2})'", html)
        if m:
            out['published'] = int(datetime.strptime(m.group(1), '%Y-%m-%d %H:%M').replace(tzinfo=timezone(timedelta(hours=8))).timestamp())
    return out


def content_blocks(html):
    """/web/mp/content 的 HTML（公众号文章页）→ (正文块, 纯文本)。只取 #js_content 正文容器；找不到就都空，不猜。"""
    if not html or 'js_content' not in html:
        return [], ''
    node = BeautifulSoup(html, 'html.parser').find(id='js_content')
    if node is None:
        return [], ''
    # 不用 wechat=True：那是去 Wechat2RSS 加的头和封面，#js_content 里没有，开了会误删以「原创」开头或带日期的真实首段
    blocks = html_blocks(node.decode_contents(), 'https://mp.weixin.qq.com/')
    return blocks, (blocks_text(blocks) if blocks else '')


def article_rows(data):
    """/web/mp/articles 的回包 → [{review_id, title, published(epoch), cover, summary, url}]"""
    rows = []
    for group in data.get('reviews') or []:
        subs = group.get('subReviews') or [group]
        for sub in subs:
            review = (sub or {}).get('review') or {}
            mp = review.get('mpInfo') or {}
            rid = review.get('reviewId')
            when = mp.get('time') or review.get('createTime')
            if not rid or not mp.get('title') or not isinstance(when, (int, float)):
                continue
            url = next((mp.get(k) for k in ('doc_url', 'url', 'link') if str(mp.get(k) or '').startswith('https://')), '') or short_url(rid)
            rows.append({'review_id': rid, 'title': str(mp['title']).strip(), 'published': int(when),
                         'cover': mp.get('pic_url') if str(mp.get('pic_url') or '').startswith('https://') else '',
                         'summary': normalize_text(str(mp.get('content') or mp.get('abstract') or '')), 'url': url})
    return rows


def _to_posts(rows, account, platform, fetched_at):
    sid = source_id(platform['id'], account['handle'])
    out = []
    for row in sorted((r for r in rows if r.get('published')), key=lambda r: r['published'], reverse=True):
        moment = datetime.fromtimestamp(row['published'], tz=timezone.utc)
        item = {
            'id': f'{sid}:{row["review_id"]}',
            'kind': 'post', 'channel': None, 'source_id': sid, 'source_name': account['name'],
            'title': row['title'], 'summary': summary_of(row['summary']), 'body': clip(row['summary'], BODY_CHARS),
            'url': row['url'] or short_url(row['review_id']),
            'image': {'url': row['cover']} if row['cover'] else None,
            'published_at': iso(moment), 'fetched_at': fetched_at,
            'lang': detect_lang(row['title'], row['summary']),
            'blogger': {'platform': platform['id'], 'handle': account['handle'],
                        'display_name': row.get('display_name') or account['name'],
                        'media': [], 'quote': None},
        }
        if row.get('avatar'):
            item['blogger']['avatar'] = row['avatar']
        if row.get('blocks'):
            item['blocks'] = row['blocks']
        out.append(normalize_overlong_title(item))
    return out


CONTENT_BACKFILL_LIMIT = 5
CONTENT_BACKFILL_PAUSE = 1.5
_CONTENT_ABORT_ERRORS = frozenset({'login_expired', 'http_429', 'rate_limited'})


def _existing_blocks_by_review_id(previous_items, sid):
    """提取历史条目中已有非空 blocks 的 review_id → 历史条目映射。"""
    known = {}
    prefix = f'{sid}:'
    for item in previous_items or ():
        if not isinstance(item, dict):
            continue
        blocks = item.get('blocks')
        if not (isinstance(blocks, list) and blocks and all(isinstance(b, dict) and b.get('type') for b in blocks)):
            continue
        item_id = item.get('id')
        if not isinstance(item_id, str) or not item_id.startswith(prefix):
            continue
        rid = item_id[len(prefix):]
        if rid and rid not in known:
            known[rid] = item
    return known


def _backfill_article_blocks(rows, sid, session, text_get, previous_items=None,
                             content_budget=CONTENT_BACKFILL_LIMIT, pause=CONTENT_BACKFILL_PAUSE,
                             sleep=time.sleep):
    """列表模式返回条目缺少 blocks 时，复用 /web/mp/content + content_blocks() 按预算与节流补拉正文块。
    已存历史 blocks 的 review_id 直接复用历史正文，跳过不重抓；单篇失败保留原 abstract 不拖垮整账号。"""
    known = _existing_blocks_by_review_id(previous_items, sid)
    if content_budget is None:
        budget = CONTENT_BACKFILL_LIMIT
    elif isinstance(content_budget, bool):
        budget = 0
    else:
        budget = max(0, int(content_budget))
    wait = 0.0 if (pause is None or isinstance(pause, bool)) else max(0.0, float(pause))
    used = 0
    for row in rows:
        if row.get('blocks'):
            continue
        rid = row.get('review_id')
        if not rid:
            continue
        prev = known.get(rid)
        if prev is not None:
            row['blocks'] = [dict(b) for b in prev['blocks']]
            prev_text = prev.get('body') or blocks_text(prev['blocks'])
            if isinstance(prev_text, str) and prev_text.strip():
                row['summary'] = prev_text
            continue
        if used >= budget:
            continue
        if wait > 0:
            sleep(wait)
        used += 1
        try:
            html = text_get(f'{BASE}/web/mp/content?' + urlencode({'reviewId': rid}), session=session)
        except WereadError as exc:
            if exc.code in _CONTENT_ABORT_ERRORS:
                break
            continue
        except Exception:
            continue
        try:
            blocks, text = content_blocks(html)
        except Exception:
            continue
        if text:
            row['summary'] = text
        if blocks:
            row['blocks'] = blocks


def wechat_posts(account, platform, fetched_at, session, get=http_json, get_text=None, limit=10, cache=None,
                 *, previous_items=None, content_budget=CONTENT_BACKFILL_LIMIT, pause=CONTENT_BACKFILL_PAUSE,
                 sleep=time.sleep):
    book = resolve_book_id(account, session, get=get, cache=cache)
    try:
        data = get(f'{BASE}/web/mp/articles?' + urlencode({'bookId': book, 'offset': 0}), session=session)
    except WereadError as exc:
        if exc.code == 'login_expired':
            raise
        data = {}     # 列表接口常回 -2041（不是登录失效）：改走 cover
    rows = article_rows(data if isinstance(data, dict) else {})
    via = 'articles'
    if rows:
        rows = sorted((r for r in rows if r.get('published')), key=lambda r: r['published'], reverse=True)[:limit]
        sid = source_id(platform['id'], account['handle'])
        _backfill_article_blocks(
            rows, sid, session, get_text or http_text,
            previous_items=previous_items,
            content_budget=content_budget,
            pause=pause,
            sleep=sleep,
        )
    else:
        cover = get(f'{BASE}/api/mp/cover?' + urlencode({'bookId': book}), session=session)
        row = cover_row(cover if isinstance(cover, dict) else {})
        if not row:
            raise WereadError('cover_missing')   # 列表和 cover 都没读到：当失败，保留旧文但不算 ok
        via = 'cover'
        text_get = get_text or http_text
        # Let the runner retain both old content and last_ok_at when content cannot be read.
        html = text_get(f'{BASE}/web/mp/content?' + urlencode({'reviewId': row['review_id']}), session=session)
        meta = content_meta(html)
        if not meta.get('published'):
            raise WereadError('content_time_missing')
        row['published'] = meta['published']
        # 这一页已经读回来了：顺手存正文块，摘要取正文前段（不多发请求）
        blocks, text = content_blocks(html)
        if text:
            row['summary'] = text
        if blocks and (len(blocks) > 1 or blocks[0]['type'] != 'p'):
            row['blocks'] = blocks
        rows = [row]
    posts = _to_posts(rows, account, platform, fetched_at)[:limit]
    return posts, via


def load_books(path=BOOKS_CACHE):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save_books(cache, path=BOOKS_CACHE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding='utf-8')


# ---------- 免登录公开微信文章页解析 book_id（绝不触碰本地会话/Cookie） ----------

_MP_PUBLIC_HOST = 'mp.weixin.qq.com'
_MP_PUBLIC_MAX_BYTES = 5 * 1024 * 1024
_MP_BIZ_DIGITS_RE = re.compile(r'^\d{5,20}$')
_MP_VAR_BIZ_PATTERNS = (
    re.compile(r'''var\s+biz\s*=\s*(?:["']{2}\s*\|\|\s*)?["']([A-Za-z0-9+/=_-]{6,64})["']'''),
    re.compile(r'''window\.__biz\s*=\s*["']([A-Za-z0-9+/=_-]{6,64})["']'''),
    re.compile(r'''__biz=([A-Za-z0-9+/=%_-]{6,80})'''),
)
_MP_NICKNAME_PATTERNS = (
    re.compile(r'''var\s+nickname\s*=\s*htmlDecode\(\s*["']([^"'\n]{1,120})["']\s*\)'''),
    re.compile(r'''var\s+nickname\s*=\s*["']([^"'\n]{1,120})["']'''),
    re.compile(r'''<strong\b[^>]*class=["'][^"']*profile_nickname[^"']*["'][^>]*>\s*([^<\n]{1,120}?)\s*</strong>''', re.I),
    re.compile(r'''id=["']js_name["'][^>]*>\s*([^<\n]{1,120}?)\s*<''', re.I),
)


def validate_mp_article_url(raw_url):
    """仅接受 https://mp.weixin.qq.com/s... 或 /mp/... 公开文章链接；拒绝凭据、控制符、其他域名。"""
    if not isinstance(raw_url, str):
        raise WereadError('bad_url')
    url = raw_url.strip()
    if not url or any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise WereadError('bad_url')
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise WereadError('bad_url') from None
    host = (parts.hostname or '').lower()
    if (parts.scheme != 'https' or host != _MP_PUBLIC_HOST or port not in (None, 443)
            or parts.username is not None or parts.password is not None):
        raise WereadError('bad_url')
    if not (parts.path == '/s' or parts.path.startswith('/s/') or parts.path.startswith('/mp/')):
        raise WereadError('bad_url')
    return url


def decode_biz_to_book_id(raw_biz):
    """Base64 解码公众号 __biz → (标准化 biz, 纯数字 biz_id, MP_WXS_<biz_id>)。"""
    if not isinstance(raw_biz, str):
        raise WereadError('invalid_biz')
    from urllib.parse import unquote
    cleaned = unquote(raw_biz).strip()
    if not cleaned or not re.fullmatch(r'[A-Za-z0-9+/=_-]{6,64}', cleaned):
        raise WereadError('invalid_biz')
    normalized = cleaned.replace('-', '+').replace('_', '/')
    padded = normalized + '=' * (-len(normalized) % 4)
    try:
        decoded = base64.b64decode(padded, validate=True).decode('ascii')
    except (ValueError, UnicodeDecodeError):
        raise WereadError('invalid_biz') from None
    if not _MP_BIZ_DIGITS_RE.fullmatch(decoded):
        raise WereadError('invalid_biz')
    return padded, decoded, f'MP_WXS_{decoded}'


def extract_biz_from_url(url):
    values = parse_qs(urlsplit(url).query).get('__biz') or []
    return values[0].strip() if values and values[0].strip() else None


def extract_biz_and_name_from_html(html):
    """从公开 mp.weixin.qq.com 文章 HTML 提取 (__biz 原文或 None, 公众号昵称或 None)。"""
    if not isinstance(html, str) or not html:
        return None, None
    biz = None
    for pat in _MP_VAR_BIZ_PATTERNS:
        m = pat.search(html)
        if m:
            biz = m.group(1).strip()
            break
    name = None
    for pat in _MP_NICKNAME_PATTERNS:
        m = pat.search(html)
        if m:
            candidate = normalize_text(html_lib.unescape(m.group(1)))
            if candidate:
                name = candidate
                break
    return biz, name


class _MpSameHostRedirect(urllib.request.HTTPRedirectHandler):
    """公开文章页仅跟随 https://mp.weixin.qq.com 同源跳转，且绝不带 Cookie。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            validate_mp_article_url(newurl)
        except WereadError:
            raise urllib.error.URLError('redirect_blocked') from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_MP_PUBLIC_OPENER = urllib.request.build_opener(_MpSameHostRedirect)


def fetch_public_mp_article(url, timeout=20, opener=None):
    """只读请求公开 mp.weixin.qq.com 文章页 HTML（绝不读、绝不传任何本地会话或 Cookie）。"""
    safe_url = validate_mp_article_url(url)
    req = urllib.request.Request(safe_url, headers={
        'User-Agent': UA,
        'Accept': 'text/html,application/xhtml+xml;q=0.9,*/*;q=0.8',
    })
    try:
        with (opener or _MP_PUBLIC_OPENER).open(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            validate_mp_article_url(final_url)
            raw = resp.read(_MP_PUBLIC_MAX_BYTES)
    except urllib.error.HTTPError as exc:
        raise WereadError(f'http_{exc.code}') from None
    except TimeoutError:
        raise WereadError('timeout') from None
    except urllib.error.URLError as exc:
        if str(exc.reason) == 'redirect_blocked':
            raise WereadError('redirect_blocked') from None
        raise WereadError('network') from None
    except (OSError, ValueError):
        raise WereadError('network') from None
    return raw.decode('utf-8', errors='replace')


def resolve_book_from_article(raw_url, *, fetch_html=None, timeout=20):
    """免登录请求公开微信文章页，解析 var biz / __biz 并 Base64 解码输出 MP_WXS_<biz> 与 bloggers.json 片段。"""
    url = validate_mp_article_url(raw_url)
    html = (fetch_html or (lambda u: fetch_public_mp_article(u, timeout=timeout)))(url)
    html_biz, name = extract_biz_and_name_from_html(html)
    raw_biz = html_biz or extract_biz_from_url(url)
    if not raw_biz:
        raise WereadError('biz_not_found')
    biz, biz_id, book_id = decode_biz_to_book_id(raw_biz)
    placeholder = name or '<请填公众号名>'
    return {
        'ok': True,
        'url': url,
        'biz': biz,
        'biz_id': biz_id,
        'book_id': book_id,
        'name': name,
        'bloggers_entry': {'handle': placeholder, 'name': placeholder, 'book_id': book_id},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m rebang.bloggers.weread')
    sub = ap.add_subparsers(dest='cmd', required=True)
    lg = sub.add_parser('login', help='扫码登录微信读书网页版，成功后写会话文件（0600，仓库外）')
    lg.add_argument('--qr-png', default=None, help='二维码图片路径；默认放进新建的私有临时目录（mktemp -d 那种，0700）')
    lg.add_argument('--wait', type=int, default=600, help='最多等几秒')
    lg.add_argument('--uid', default=None, help='接着等同一个二维码（验证码步骤用）')
    lg.add_argument('--otp', default='')
    lg.add_argument('--session', default=str(DEFAULT_SESSION))
    st = sub.add_parser('status', help='只看会话文件在不在、能不能读到书架（不打印内容）')
    st.add_argument('--session', default=str(DEFAULT_SESSION))
    rb = sub.add_parser('resolve-book', help='免登录解析公开 mp.weixin.qq.com 文章链接 → MP_WXS_<biz> 与 bloggers.json 片段')
    rb.add_argument('url', help='公开 https://mp.weixin.qq.com/... 文章 URL')
    rb.add_argument('--timeout', type=int, default=20, help='公开请求超时秒数')
    args = ap.parse_args(argv)
    if args.cmd == 'resolve-book':
        try:
            result = resolve_book_from_article(args.url, timeout=args.timeout)
        except WereadError as exc:
            print(json.dumps({'ok': False, 'error': exc.code}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == 'login':
        problem = private_file.account_problem()
        if problem:
            print(json.dumps({'step': 'failed', 'error': problem}, ensure_ascii=False))
            return 1
        qr_png = args.qr_png or str(Path(tempfile.mkdtemp(prefix='weread-qr-')) / 'weread-login-qr.png')
        try:
            return 0 if login(qr_png, args.wait, args.uid, args.otp, Path(args.session)) else 1
        except WereadError as exc:
            print(json.dumps({'step': 'failed', 'error': exc.code}, ensure_ascii=False))
            return 1
    try:
        session = load_session(args.session)
    except Exception as exc:   # 不在、不可进入、不安全、内容不对：一律当没有会话
        print(json.dumps({'session': False, 'error': getattr(exc, 'code', 'session_unreadable'), 'path': str(args.session)}))
        return 1
    try:
        confirm_user(session)   # 只有用户接口明确回了本人的 userVid 才算有效；其它任何回包都当无效。
        # renewable 只说文件里有没有续期令牌（不含值），便于扫码后确认自动续期能接上
        print(json.dumps({'session': True, 'valid': True, 'renewable': 'rt' in session, 'path': str(args.session)}))
        return 0
    except WereadError as exc:
        print(json.dumps({'session': True, 'valid': False, 'error': exc.code, 'path': str(args.session)}))
        return 1
    except Exception:
        print(json.dumps({'session': True, 'valid': False, 'error': 'status_failed', 'path': str(args.session)}))
        return 1


if __name__ == '__main__':
    sys.exit(main())
