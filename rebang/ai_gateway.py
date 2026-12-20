"""拾光资讯统一 DO Gemini 网关客户端公共契约与安全校验（纯 stdlib，零外部依赖）。

安全红线：
1. 网关 URL 严格白名单：仅允许 https://ai-gw.kwinweng.com 及单测 loopback（127.0.0.1 / localhost / ::1），
   拒绝任何外网明文 HTTP、非白名单域名、userinfo、query/fragment、非法路径与控制字符。
2. 模型别名白名单：仅允许常规路由别名 flash-lite / 3.8-flash，报错绝不回显输入值。
3. 传输隔离：强制无代理（不装 ProxyHandler）、禁重定向（301/302/303/307/308 直接抛错）、0 自动重试、
   响应体上限 2MB，严禁发送 DeepSeek 专有 thinking 字段。
4. 零密钥泄漏：任何日志、事件或异常信息均不回显 Token/Key 或上游原始响应全文。
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

OFFICIAL_GATEWAY_HOST = 'ai-gw.kwinweng.com'
OFFICIAL_GATEWAY_ORIGIN = 'https://ai-gw.kwinweng.com'
GATEWAY_CHAT_PATH = '/v1/chat/completions'
LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})

ENV_GATEWAY_URL = 'REBANG_AI_GATEWAY_URL'
ENV_GATEWAY_TOKEN = 'REBANG_AI_GATEWAY_TOKEN'
ENV_GATEWAY_TRANSLATE_MODEL = 'REBANG_AI_GATEWAY_TRANSLATE_MODEL'
ENV_GATEWAY_BRIEF_MODEL = 'REBANG_AI_GATEWAY_BRIEF_MODEL'

DEFAULT_TRANSLATE_MODEL = 'flash-lite'
DEFAULT_BRIEF_MODEL = '3.8-flash'
ALLOWED_GATEWAY_MODELS = frozenset({DEFAULT_TRANSLATE_MODEL, DEFAULT_BRIEF_MODEL})

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ERROR_BODY_BYTES = 16 * 1024
REDIRECT_HTTP_CODES = frozenset({301, 302, 303, 307, 308})
_SAFE_ERROR_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_BEARER_RE = re.compile(r'Bearer\s+\S+', re.IGNORECASE)
_SK_KEY_RE = re.compile(r'sk-[A-Za-z0-9_-]{6,}')
_AIZA_KEY_RE = re.compile(r'AIza[0-9A-Za-z_-]{20,}')


class GatewayConfigError(ValueError):
    """网关配置非法；附带脱敏错误码，绝不回显原始 URL/Token/Model。"""

    def __init__(self, message: str, *, code: str = 'invalid_gateway_config') -> None:
        super().__init__(message)
        self.code = code


class GatewayRedirectError(RuntimeError):
    """网关请求收到 HTTP 重定向，立即中止防止 Authorization 头外泄。"""


@dataclass(frozen=True)
class GatewayConfig:
    url: str
    token: str
    model: str
    is_loopback: bool = False

    def __repr__(self) -> str:
        return (
            f'GatewayConfig(url={self.url!r}, token="[REDACTED]", '
            f'model={self.model!r}, is_loopback={self.is_loopback!r})'
        )


@dataclass(frozen=True)
class GatewayFallbackDecision:
    should_fallback: bool
    reason: str
    http_status: int | None = None
    error_code: str | None = None
    fallback_recommended: bool | None = None
    trip_circuit: bool = False


class GatewayNoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """显式拒绝所有 3xx 重定向，绝不跟随也不转发 Authorization 头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise GatewayRedirectError(f'http redirect {code} forbidden')

    def http_error_301(self, req, fp, code, msg, headers):
        raise GatewayRedirectError('http redirect 301 forbidden')

    def http_error_302(self, req, fp, code, msg, headers):
        raise GatewayRedirectError('http redirect 302 forbidden')

    def http_error_303(self, req, fp, code, msg, headers):
        raise GatewayRedirectError('http redirect 303 forbidden')

    def http_error_307(self, req, fp, code, msg, headers):
        raise GatewayRedirectError('http redirect 307 forbidden')

    def http_error_308(self, req, fp, code, msg, headers):
        raise GatewayRedirectError('http redirect 308 forbidden')


def build_gateway_opener(*, allow_http: bool = False) -> urllib.request.OpenerDirector:
    """构造无代理、禁重定向、无 file/ftp 的极简网关 HTTP Opener。"""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler())
    if allow_http:
        opener.add_handler(urllib.request.HTTPHandler())
    opener.add_handler(GatewayNoRedirectHandler())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.UnknownHandler())
    return opener


GATEWAY_HTTPS_OPENER = build_gateway_opener(allow_http=False)
GATEWAY_LOOPBACK_OPENER = build_gateway_opener(allow_http=True)


def opener_for_gateway(config: GatewayConfig) -> urllib.request.OpenerDirector:
    return GATEWAY_LOOPBACK_OPENER if config.is_loopback else GATEWAY_HTTPS_OPENER


def validate_gateway_url(raw_url: str, *, allow_loopback: bool = True) -> tuple[str, bool]:
    """校验并规范化网关 URL，返回 (chat_completions_url, is_loopback)。"""
    if not isinstance(raw_url, str) or not raw_url or raw_url != raw_url.strip():
        raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')

    parts = urlsplit(raw_url)
    if parts.username is not None or parts.password is not None:
        raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
    if parts.query or parts.fragment or not parts.hostname:
        raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
    if parts.path not in ('', '/', GATEWAY_CHAT_PATH):
        raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
    try:
        port = parts.port
    except ValueError:
        raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url') from None
    if port is not None and not (1 <= port <= 65535):
        raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')

    host = parts.hostname.lower()
    if host == OFFICIAL_GATEWAY_HOST:
        if parts.scheme != 'https':
            raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
        if port not in (None, 443):
            raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
        if parts.netloc not in (OFFICIAL_GATEWAY_HOST, f'{OFFICIAL_GATEWAY_HOST}:443'):
            raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
        return f'{OFFICIAL_GATEWAY_ORIGIN}{GATEWAY_CHAT_PATH}', False

    if allow_loopback and host in LOOPBACK_HOSTS:
        if parts.scheme not in ('http', 'https'):
            raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')
        host_part = f'[{host}]' if ':' in host else host
        netloc = f'{host_part}:{port}' if port is not None else host_part
        return f'{parts.scheme}://{netloc}{GATEWAY_CHAT_PATH}', True

    raise GatewayConfigError('gateway url not allowed', code='invalid_gateway_url')


def validate_gateway_model(model: str) -> str:
    """校验网关模型别名，仅放行常规路由白名单，报错绝不回显输入值。"""
    if not isinstance(model, str) or model not in ALLOWED_GATEWAY_MODELS:
        raise GatewayConfigError('gateway model not allowed', code='invalid_gateway_model')
    return model


def resolve_gateway_config(
    env: Mapping[str, str] | None = None,
    *,
    model_env: str,
    default_model: str,
    allow_loopback: bool = True,
) -> GatewayConfig | None:
    """解析可选网关配置；未设置 REBANG_AI_GATEWAY_URL（或为空）时返回 None。"""
    environ = os.environ if env is None else env
    raw_url = environ.get(ENV_GATEWAY_URL)
    if raw_url is None or raw_url == '':
        return None

    normalized_url, is_loopback = validate_gateway_url(raw_url, allow_loopback=allow_loopback)

    raw_token = environ.get(ENV_GATEWAY_TOKEN, '')
    if not isinstance(raw_token, str) or not raw_token.strip():
        raise GatewayConfigError('gateway token env not set', code='gateway_token_missing')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_token):
        raise GatewayConfigError('invalid gateway token', code='invalid_gateway_token')
    token = raw_token.strip()

    raw_model = environ.get(model_env)
    if raw_model is None or raw_model == '':
        model = validate_gateway_model(default_model)
    else:
        model = validate_gateway_model(raw_model)

    return GatewayConfig(url=normalized_url, token=token, model=model, is_loopback=is_loopback)


def strip_deepseek_only_fields(body: Mapping[str, Any]) -> dict[str, Any]:
    """返回剥离 DeepSeek 专有字段（严禁发送 thinking）后的网关请求体副本。"""
    cleaned = dict(body)
    cleaned.pop('thinking', None)
    return cleaned


def _parse_safe_error_payload(raw_bytes: bytes) -> tuple[str | None, bool | None]:
    if not raw_bytes:
        return None, None
    try:
        parsed = json.loads(raw_bytes.decode('utf-8', errors='ignore'))
    except ValueError:
        return None, None
    if not isinstance(parsed, dict):
        return None, None
    err_obj = parsed.get('error')
    target = err_obj if isinstance(err_obj, dict) else parsed

    raw_code = target.get('code')
    safe_code = (
        raw_code
        if isinstance(raw_code, str) and _SAFE_ERROR_CODE_RE.fullmatch(raw_code)
        else None
    )
    raw_fb = target.get('fallback_recommended')
    fallback_rec = raw_fb if isinstance(raw_fb, bool) else None
    return safe_code, fallback_rec


def classify_gateway_http_error(exc: urllib.error.HTTPError) -> GatewayFallbackDecision:
    """判定网关 HTTP 错误是否触发 DeepSeek 自动降级（仅 429 与 5xx）。"""
    code = int(getattr(exc, 'code', 0) or 0)
    raw_bytes = b''
    try:
        raw_bytes = exc.read(MAX_ERROR_BODY_BYTES) or b''
    except Exception:  # noqa: BLE001
        raw_bytes = b''

    error_code, fallback_rec = _parse_safe_error_payload(raw_bytes)
    if code == 429:
        budget_hit = error_code == 'GATEWAY_BUDGET_EXCEEDED'
        trip = bool(budget_hit or fallback_rec is True)
        if budget_hit:
            reason = 'http_429_budget_exceeded'
        elif fallback_rec is True:
            reason = 'http_429_fallback_recommended'
        else:
            reason = 'http_429'
        return GatewayFallbackDecision(
            should_fallback=True,
            reason=reason,
            http_status=429,
            error_code=error_code,
            fallback_recommended=fallback_rec,
            trip_circuit=trip,
        )
    if 500 <= code <= 599:
        return GatewayFallbackDecision(
            should_fallback=True,
            reason=f'http_{code}',
            http_status=code,
            error_code=error_code,
            fallback_recommended=fallback_rec,
            trip_circuit=False,
        )
    return GatewayFallbackDecision(
        should_fallback=False,
        reason=f'http_{code}',
        http_status=code,
        error_code=error_code,
        fallback_recommended=fallback_rec,
        trip_circuit=False,
    )


def classify_gateway_transport_error(exc: BaseException) -> GatewayFallbackDecision:
    """判定网关网络/超时异常是否触发 DeepSeek 自动降级（重定向绝不降级掩盖）。"""
    if isinstance(exc, GatewayRedirectError):
        return GatewayFallbackDecision(should_fallback=False, reason='redirect_forbidden')
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return GatewayFallbackDecision(should_fallback=True, reason='timeout')
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            return GatewayFallbackDecision(should_fallback=True, reason='timeout')
        return GatewayFallbackDecision(should_fallback=True, reason='network')
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return GatewayFallbackDecision(should_fallback=True, reason='network')
    return GatewayFallbackDecision(should_fallback=False, reason=f'error_{type(exc).__name__}')


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """从日志或错误文本中清除所有 Token、API Key 与 Authorization Bearer。"""
    cleaned = str(text)
    for secret in secrets:
        if isinstance(secret, str) and secret:
            cleaned = cleaned.replace(secret, '[REDACTED]')
    cleaned = _BEARER_RE.sub('Bearer [REDACTED]', cleaned)
    cleaned = _SK_KEY_RE.sub('[REDACTED_KEY]', cleaned)
    cleaned = _AIZA_KEY_RE.sub('[REDACTED_KEY]', cleaned)
    return cleaned


def format_fallback_event(
    *,
    component: str,
    gateway_model: str,
    fallback_model: str,
    decision: GatewayFallbackDecision,
    fallback_available: bool = True,
) -> dict[str, Any]:
    """构造严格白名单字段的脱敏降级事件（不含 Token、URL、Prompt 或上游原文）。"""
    return {
        'event': 'gateway_fallback',
        'component': component,
        'from_provider': 'ai-gateway',
        'to_provider': 'deepseek' if fallback_available else 'none',
        'gateway_model': gateway_model,
        'fallback_model': fallback_model,
        'fallback_available': fallback_available,
        'reason': decision.reason,
        'http_status': decision.http_status,
        'error_code': decision.error_code,
        'fallback_recommended': decision.fallback_recommended,
        'circuit_tripped': decision.trip_circuit,
    }
