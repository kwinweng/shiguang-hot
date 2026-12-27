"""Isolated single-request HTTP gateway subprocess for `#/learn` (pure stdlib + `rebang.ai_gateway`).

Completely independent from `rebang/longform_points/_worker.py`.

Hard contract (spec-v2-locked §1, §5.4):
- Locks `model="3.8-flash"`, `reasoning_effort="low"`, `ALLOW_DEEPSEEK_FALLBACK=False`,
  `MAX_RETRIES=0`, `stream=False`, `response_format={"type":"json_object"}`.
- Uses `strip_deepseek_only_fields` and `opener_for_gateway` (no proxy, no redirects).
- Receives token ONLY via stdin JSON pipe (never argv/env/disk).
- Explicit `socket_timeout=25.0s` + self-terminating `SIGALRM=35s` (parent enforces SIGKILL at 35s).
- Accepts ONLY `finish_reason == "stop"`, valid non-contradictory `usage`, AND strict duplicate-key-free
  JSON object content (`finish_reason == "length"` even with parseable JSON is UNCONDITIONALLY REJECTED).
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import signal
import sys
import urllib.error
import urllib.request
from typing import Any

if __package__ in (None, ''):
    _ROOT = str(Path(__file__).resolve().parents[2])
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

from rebang.ai_gateway import (
    GatewayConfig,
    GatewayConfigError,
    GatewayRedirectError,
    MAX_RESPONSE_BYTES,
    classify_gateway_http_error,
    classify_gateway_transport_error,
    opener_for_gateway,
    redact_secrets,
    sanitize_finish_reason,
    strip_deepseek_only_fields,
    validate_gateway_model,
    validate_gateway_url,
)
from rebang.learn_map.ledger import validate_and_compute_actual_tokens
from rebang.learn_map.schema import (
    ALLOW_DEEPSEEK_FALLBACK,
    MAX_RETRIES,
    MODEL,
    REASONING_EFFORT,
    StrictJSONError,
    is_strict_int,
    strict_json_loads,
)

DEFAULT_SOCKET_TIMEOUT_SECONDS = 25.0
MAX_WORKER_WALL_SECONDS = 35
_ALLOWED_MAX_TOKENS_CAP = 4096


def _on_wall_alarm(_signum: int, _frame: Any) -> None:
    os._exit(124)


def _arm_wall_alarm(seconds: Any) -> int:
    try:
        secs = int(math.ceil(float(seconds)))
    except (TypeError, ValueError):
        secs = MAX_WORKER_WALL_SECONDS
    bounded = max(1, min(MAX_WORKER_WALL_SECONDS, secs))
    if hasattr(signal, 'SIGALRM') and hasattr(signal, 'alarm'):
        signal.signal(signal.SIGALRM, _on_wall_alarm)
        signal.alarm(bounded)
    return bounded


def _emit(payload: dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + '\n')
    sys.stdout.flush()
    return 0


def _fail(
    reason: str,
    *,
    http_status: int | None = None,
    error_code: str | None = None,
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
    usage_valid: bool = False,
    usage_error: str | None = None,
) -> dict[str, Any]:
    return {
        'ok': False,
        'reason': reason,
        'http_status': http_status,
        'error_code': error_code,
        'finish_reason': finish_reason,
        'usage': usage or {},
        'usage_valid': usage_valid,
        'usage_error': usage_error,
        'model': MODEL,
        'reasoning_effort': REASONING_EFFORT,
        'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
        'max_retries': MAX_RETRIES,
    }


def execute_single_request(spec: dict[str, Any]) -> dict[str, Any]:
    raw_url = spec.get('url', '')
    token = spec.get('token', '')
    req_model = spec.get('model', MODEL)
    allow_loopback = bool(spec.get('allow_loopback', False))
    try:
        socket_timeout = float(spec.get('socket_timeout', DEFAULT_SOCKET_TIMEOUT_SECONDS))
    except (TypeError, ValueError):
        socket_timeout = DEFAULT_SOCKET_TIMEOUT_SECONDS
    socket_timeout = max(0.2, min(DEFAULT_SOCKET_TIMEOUT_SECONDS, socket_timeout))
    body = spec.get('body')

    # Strictly lock model to '3.8-flash' (never downgrade to flash-lite or anything else).
    if req_model != MODEL:
        return _fail('locked_model_mismatch')

    try:
        normalized_url, is_loopback = validate_gateway_url(raw_url, allow_loopback=allow_loopback)
        validated_model = validate_gateway_model(MODEL)
    except GatewayConfigError as exc:
        return _fail(exc.code)

    if not isinstance(token, str) or not token.strip() or not isinstance(body, dict):
        return _fail('invalid_worker_spec')

    max_tokens = body.get('max_tokens')
    if not is_strict_int(max_tokens) or not (1 <= max_tokens <= _ALLOWED_MAX_TOKENS_CAP):
        return _fail('invalid_max_tokens')

    config = GatewayConfig(
        url=normalized_url,
        token=token.strip(),
        model=validated_model,
        is_loopback=is_loopback,
    )
    clean_body = strip_deepseek_only_fields(body)
    clean_body['model'] = MODEL
    clean_body['reasoning_effort'] = REASONING_EFFORT
    clean_body['stream'] = False
    clean_body['response_format'] = {'type': 'json_object'}
    clean_body['max_tokens'] = max_tokens

    req = urllib.request.Request(
        config.url,
        data=json.dumps(clean_body, ensure_ascii=False).encode('utf-8'),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {config.token}',
            'User-Agent': 'shiguang-hot-learn-map/1',
        },
    )
    opener = opener_for_gateway(config)
    try:
        with opener.open(req, timeout=socket_timeout) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    except GatewayRedirectError:
        return _fail('redirect_forbidden')
    except urllib.error.HTTPError as exc:
        decision = classify_gateway_http_error(exc)
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        return _fail(
            decision.reason,
            http_status=decision.http_status,
            error_code=decision.error_code,
        )
    except Exception as exc:  # noqa: BLE001
        decision = classify_gateway_transport_error(exc)
        return _fail(redact_secrets(decision.reason, (config.token,)))

    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        return _fail('response_too_large', http_status=200)

    try:
        reply = strict_json_loads(raw_bytes, max_bytes=MAX_RESPONSE_BYTES)
    except StrictJSONError as exc:
        return _fail(f'malformed_reply_{exc.code}', http_status=200)

    if not isinstance(reply, dict):
        return _fail('malformed_reply_root', http_status=200)

    parsed_usage, actual_tokens, usage_err = validate_and_compute_actual_tokens(reply.get('usage'))
    usage_valid = usage_err is None and parsed_usage is not None and actual_tokens is not None and actual_tokens > 0
    safe_usage = parsed_usage or {}

    choices = reply.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return _fail(
            'missing_choices',
            http_status=200,
            usage=safe_usage,
            usage_valid=usage_valid,
            usage_error=usage_err,
        )

    first = choices[0]
    finish_reason = sanitize_finish_reason(first.get('finish_reason'))
    # CRITICAL: Reject ANY finish_reason != "stop" (including "length" + valid JSON!).
    if finish_reason != 'stop':
        return _fail(
            f'finish_{finish_reason}',
            http_status=200,
            finish_reason=finish_reason,
            usage=safe_usage,
            usage_valid=usage_valid,
            usage_error=usage_err,
        )

    if not usage_valid:
        return _fail(
            f'malformed_usage:{usage_err or "zero_usage"}',
            http_status=200,
            finish_reason=finish_reason,
            usage=safe_usage,
            usage_valid=False,
            usage_error=usage_err or 'zero_usage',
        )

    message = first.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        return _fail(
            'empty_content',
            http_status=200,
            finish_reason=finish_reason,
            usage=safe_usage,
            usage_valid=usage_valid,
            usage_error=usage_err,
        )

    # Strictly validate content is a duplicate-key-free JSON object.
    try:
        parsed_content = strict_json_loads(content, max_bytes=MAX_RESPONSE_BYTES)
    except StrictJSONError as exc:
        return _fail(
            f'malformed_content_{exc.code}',
            http_status=200,
            finish_reason=finish_reason,
            usage=safe_usage,
            usage_valid=usage_valid,
            usage_error=usage_err,
        )
    if not isinstance(parsed_content, dict):
        return _fail(
            'content_not_json_object',
            http_status=200,
            finish_reason=finish_reason,
            usage=safe_usage,
            usage_valid=usage_valid,
            usage_error=usage_err,
        )

    return {
        'ok': True,
        'content': content,
        'parsed_content': parsed_content,
        'finish_reason': finish_reason,
        'http_status': 200,
        'error_code': None,
        'usage': safe_usage,
        'usage_valid': True,
        'usage_error': None,
        'model': MODEL,
        'reasoning_effort': REASONING_EFFORT,
        'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
        'max_retries': MAX_RETRIES,
    }


def main() -> int:
    _arm_wall_alarm(MAX_WORKER_WALL_SECONDS)
    try:
        raw_in = sys.stdin.read()
        spec = strict_json_loads(raw_in, max_bytes=MAX_RESPONSE_BYTES)
        if not isinstance(spec, dict):
            return _emit(_fail('invalid_worker_input'))
    except Exception:  # noqa: BLE001
        return _emit(_fail('invalid_worker_input'))
    if 'wall_timeout' in spec:
        _arm_wall_alarm(spec.get('wall_timeout'))
    return _emit(execute_single_request(spec))


if __name__ == '__main__':
    raise SystemExit(main())
