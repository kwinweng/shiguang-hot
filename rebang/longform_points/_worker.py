"""Isolated single-request HTTP worker subprocess for hard wall-clock timeout enforcement (A4).

Invoked by `rebang.longform_points.generate` via `subprocess.Popen` with stdin JSON pipe
(so the gateway token NEVER appears in argv, env, or disk). The parent process enforces a
hard wall-clock timeout (`<= 30s`) with SIGKILL, guaranteeing even slow-trickle responses
are terminated cleanly without blocking `:05` publishing.
"""
from __future__ import annotations

import json
import math
import os
import signal
import sys
import urllib.error
import urllib.request
from typing import Any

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
    sanitize_usage,
    strip_deepseek_only_fields,
    validate_gateway_model,
    validate_gateway_url,
)


MAX_WORKER_WALL_SECONDS = 30


def _on_wall_alarm(_signum: int, _frame: Any) -> None:
    os._exit(124)


def _arm_wall_alarm(seconds: Any) -> int:
    """Arm SIGALRM self-termination so the worker never lingers as an orphan if parent dies (N1)."""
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


def execute_single_request(spec: dict[str, Any]) -> dict[str, Any]:
    raw_url = spec.get('url', '')
    token = spec.get('token', '')
    model = spec.get('model', '')
    allow_loopback = bool(spec.get('allow_loopback', False))
    socket_timeout = float(spec.get('socket_timeout', 25.0))
    body = spec.get('body')

    try:
        normalized_url, is_loopback = validate_gateway_url(raw_url, allow_loopback=allow_loopback)
        validated_model = validate_gateway_model(model)
    except GatewayConfigError as exc:
        return {'ok': False, 'reason': exc.code, 'http_status': None, 'error_code': None, 'usage': {}}

    if not isinstance(token, str) or not token.strip() or not isinstance(body, dict):
        return {'ok': False, 'reason': 'invalid_worker_spec', 'http_status': None, 'error_code': None, 'usage': {}}

    config = GatewayConfig(url=normalized_url, token=token.strip(), model=validated_model, is_loopback=is_loopback)
    clean_body = strip_deepseek_only_fields(body)
    clean_body['model'] = config.model
    clean_body['stream'] = False

    req = urllib.request.Request(
        config.url,
        data=json.dumps(clean_body, ensure_ascii=False).encode('utf-8'),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {config.token}',
            'User-Agent': 'shiguang-hot-longform-points/1',
        },
    )
    opener = opener_for_gateway(config)
    try:
        with opener.open(req, timeout=socket_timeout) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    except GatewayRedirectError:
        return {'ok': False, 'reason': 'redirect_forbidden', 'http_status': None, 'error_code': None, 'usage': {}}
    except urllib.error.HTTPError as exc:
        decision = classify_gateway_http_error(exc)
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        return {
            'ok': False,
            'reason': decision.reason,
            'http_status': decision.http_status,
            'error_code': decision.error_code,
            'usage': {},
        }
    except Exception as exc:  # noqa: BLE001
        decision = classify_gateway_transport_error(exc)
        return {
            'ok': False,
            'reason': redact_secrets(decision.reason, (config.token,)),
            'http_status': None,
            'error_code': None,
            'usage': {},
        }

    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        return {'ok': False, 'reason': 'response_too_large', 'http_status': 200, 'error_code': None, 'usage': {}}

    try:
        reply = json.loads(raw_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {'ok': False, 'reason': 'malformed_json_reply', 'http_status': 200, 'error_code': None, 'usage': {}}

    if not isinstance(reply, dict):
        return {'ok': False, 'reason': 'malformed_reply_root', 'http_status': 200, 'error_code': None, 'usage': {}}

    usage = sanitize_usage(reply.get('usage'))
    choices = reply.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return {'ok': False, 'reason': 'missing_choices', 'http_status': 200, 'error_code': None, 'usage': usage}

    first = choices[0]
    finish_reason = sanitize_finish_reason(first.get('finish_reason'))
    message = first.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        return {
            'ok': False,
            'reason': f'empty_content:{finish_reason}',
            'http_status': 200,
            'error_code': None,
            'usage': usage,
        }

    return {
        'ok': True,
        'content': content,
        'finish_reason': finish_reason,
        'usage': usage,
    }


def main() -> int:
    _arm_wall_alarm(MAX_WORKER_WALL_SECONDS)
    try:
        raw_in = sys.stdin.read()
        spec = json.loads(raw_in)
        if not isinstance(spec, dict):
            return _emit({'ok': False, 'reason': 'invalid_worker_input', 'http_status': None, 'error_code': None, 'usage': {}})
    except Exception:  # noqa: BLE001
        return _emit({'ok': False, 'reason': 'invalid_worker_input', 'http_status': None, 'error_code': None, 'usage': {}})
    if 'wall_timeout' in spec:
        _arm_wall_alarm(spec.get('wall_timeout'))
    return _emit(execute_single_request(spec))


if __name__ == '__main__':
    raise SystemExit(main())
