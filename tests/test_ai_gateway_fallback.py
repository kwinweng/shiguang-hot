"""Unit, loopback E2E, and red-team tests for item:865 PR-1 (DO Gemini gateway + DeepSeek fallback)."""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from rebang import ai_gateway as gw
from rebang.brief import __main__ as brief_cli
from rebang.brief import generate as brief_gen
from rebang.translate import Cache
from rebang.translate.request_state import RequestStore
from tests.test_rebang_brief import NOW, _valid_mock_reply, _write_synthetic_inputs
from tests.test_translate_prompt_quality_contract import _valid_batch_payload
from tools import eval_translate_prompt_ab as ab
from tools import translate_deepseek as runner


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _LoopbackGatewayServer:
    """Real local loopback HTTP server for end-to-end no-proxy/no-redirect/fallback tests."""

    def __init__(self, handler_fn):
        self._handler_fn = handler_fn
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length') or '0')
                raw = self.rfile.read(length) if length else b''
                try:
                    parsed = json.loads(raw.decode('utf-8')) if raw else None
                except ValueError:
                    parsed = None
                rec = {
                    'method': 'POST',
                    'path': self.path,
                    'authorization': self.headers.get('Authorization'),
                    'body': parsed,
                }
                with parent._lock:
                    parent.requests.append(rec)
                status, headers, payload = parent._handler_fn(rec)
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                if isinstance(payload, (dict, list)):
                    encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                    self.send_header('Content-Type', 'application/json')
                elif isinstance(payload, bytes):
                    encoded = payload
                else:
                    encoded = str(payload).encode('utf-8')
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self):
                with parent._lock:
                    parent.requests.append({
                        'method': 'GET',
                        'path': self.path,
                        'authorization': self.headers.get('Authorization'),
                    })
                self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A002
                pass

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f'http://127.0.0.1:{self.port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


@pytest.fixture
def configured_translate(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'REPO', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'sk-deepseek-fallback-secret-9999')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', 'deepseek-flash')
    monkeypatch.delenv('REBANG_TRANSLATE_KEY_ENV', raising=False)
    monkeypatch.delenv('REBANG_TRANSLATE_URL', raising=False)
    monkeypatch.delenv('REBANG_TRANSLATE_EFFORT', raising=False)
    monkeypatch.delenv('REBANG_AI_GATEWAY_URL', raising=False)
    monkeypatch.delenv('REBANG_AI_GATEWAY_TOKEN', raising=False)
    monkeypatch.delenv('REBANG_AI_GATEWAY_TRANSLATE_MODEL', raising=False)
    cache = Cache(tmp_path / 'translate/cache.json')
    private = tmp_path / 'var/rebang/translate-private'
    private.mkdir(parents=True, mode=0o700)
    RequestStore.create(private / 'requests.sqlite3')
    return cache


# ---------------------------------------------------------------------------
# 1. URL / model / token validation & transport security red-team
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ('raw_url', 'expected_url', 'expected_loopback'),
    [
        ('https://ai-gw.kwinweng.com', 'https://ai-gw.kwinweng.com/v1/chat/completions', False),
        ('https://ai-gw.kwinweng.com/', 'https://ai-gw.kwinweng.com/v1/chat/completions', False),
        ('https://ai-gw.kwinweng.com:443', 'https://ai-gw.kwinweng.com/v1/chat/completions', False),
        ('https://ai-gw.kwinweng.com/v1/chat/completions', 'https://ai-gw.kwinweng.com/v1/chat/completions', False),
        ('http://127.0.0.1:18422', 'http://127.0.0.1:18422/v1/chat/completions', True),
        ('http://127.0.0.1:18422/v1/chat/completions', 'http://127.0.0.1:18422/v1/chat/completions', True),
        ('https://127.0.0.1:18422', 'https://127.0.0.1:18422/v1/chat/completions', True),
        ('http://localhost:18422', 'http://localhost:18422/v1/chat/completions', True),
        ('http://[::1]:18422', 'http://[::1]:18422/v1/chat/completions', True),
    ],
)
def test_validate_gateway_url_accepts_official_and_loopback(raw_url, expected_url, expected_loopback):
    url, is_loopback = gw.validate_gateway_url(raw_url)
    assert url == expected_url
    assert is_loopback is expected_loopback
    if expected_loopback:
        with pytest.raises(gw.GatewayConfigError):
            gw.validate_gateway_url(raw_url, allow_loopback=False)


@pytest.mark.parametrize(
    'bad_url',
    [
        'http://ai-gw.kwinweng.com',
        'http://ai-gw.kwinweng.com/v1/chat/completions',
        'https://evil.example/v1/chat/completions',
        'https://ai-gw.kwinweng.com.evil.com',
        'https://user:pass@ai-gw.kwinweng.com',
        'https://ai-gw.kwinweng.com@evil.example',
        'https://ai-gw.kwinweng.com:8443',
        'https://ai-gw.kwinweng.com/v1/other',
        'https://ai-gw.kwinweng.com/../secret',
        'https://ai-gw.kwinweng.com?redirect=https://evil.example',
        'https://ai-gw.kwinweng.com#frag',
        'https://api.deepseek.com/chat/completions',
        'http://169.254.169.254/latest/meta-data',
        'http://10.0.0.1:18422',
        'http://0.0.0.0:18422',
        'file:///etc/passwd',
        'https://ai-gw.kwinweng.com\r\nX-Injected: 1',
        ' https://ai-gw.kwinweng.com ',
        '   ',
        'https://AI-GW.KWINWENG.COM',
    ],
)
def test_validate_gateway_url_rejects_every_invalid_url_without_echo(bad_url):
    with pytest.raises(gw.GatewayConfigError) as exc_info:
        gw.validate_gateway_url(bad_url)
    assert exc_info.value.code == 'invalid_gateway_url'
    assert bad_url.strip() not in str(exc_info.value) if bad_url.strip() else True


@pytest.mark.parametrize(
    'bad_model',
    [
        '3.1-pro-preview',
        'gemini-2.5-flash',
        'gemini-nano-banana',
        'deepseek-pro',
        'deepseek-flash',
        'gw-secret-token-pasted-here',
        '',
    ],
)
def test_validate_gateway_model_rejects_unapproved_without_echo(bad_model):
    with pytest.raises(gw.GatewayConfigError) as exc_info:
        gw.validate_gateway_model(bad_model)
    assert exc_info.value.code == 'invalid_gateway_model'
    if bad_model:
        assert bad_model not in str(exc_info.value)


def test_gateway_opener_disables_proxy_file_ftp_and_redirects():
    for opener, expect_http in ((gw.GATEWAY_HTTPS_OPENER, False), (gw.GATEWAY_LOOPBACK_OPENER, True)):
        assert not any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers)
        assert not any(isinstance(h, (urllib.request.FileHandler, urllib.request.FTPHandler)) for h in opener.handlers)
        assert any(isinstance(h, urllib.request.HTTPSHandler) for h in opener.handlers)
        assert any(isinstance(h, urllib.request.HTTPHandler) for h in opener.handlers) is expect_http
        assert any(isinstance(h, gw.GatewayNoRedirectHandler) for h in opener.handlers)

    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/chat/completions', token='gw-super-secret-xyz', model='flash-lite')
    assert 'gw-super-secret-xyz' not in repr(cfg)


@pytest.mark.parametrize('redirect_code', [301, 302, 303, 307, 308])
def test_gateway_loopback_blocks_redirects_and_ignores_proxy_env(configured_translate, monkeypatch, capsys, redirect_code):
    gw_token = 'gw-token-must-never-redirect-98765'
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:9')

    def handle(rec):
        return redirect_code, {'Location': f'http://127.0.0.1:{srv.port}/stolen'}, b''

    with _LoopbackGatewayServer(handle) as srv:
        configured_translate.want('Hello world', 'en', kind='title')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
        ds_calls = []
        monkeypatch.setattr(runner.OPENER, 'open', lambda req, timeout: ds_calls.append(req))

        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'])

    assert rc == 2
    assert len(srv.requests) == 1
    assert srv.requests[0]['path'] == '/v1/chat/completions'
    assert ds_calls == []
    captured = capsys.readouterr()
    assert gw_token not in captured.out
    assert gw_token not in captured.err
    assert 'redirect forbidden' in captured.out


# ---------------------------------------------------------------------------
# 2. tools/translate_deepseek.py gateway success + automatic fallback E2E
# ---------------------------------------------------------------------------

def test_translate_gateway_success_no_thinking_and_no_deepseek_call(configured_translate, monkeypatch, capsys):
    gw_token = 'gw-live-secret-token-alpha'
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')

    def handle(rec):
        assert rec['path'] == '/v1/chat/completions'
        assert rec['authorization'] == f'Bearer {gw_token}'
        assert rec['body']['model'] == 'flash-lite'
        assert 'thinking' not in rec['body']
        assert json.loads(rec['body']['messages'][1]['content']) == {'1': 'Gateway news item'}
        return 200, {}, {
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"网关新闻条目"}'}}],
            'usage': {'prompt_tokens': 18, 'completion_tokens': 7},
        }

    with _LoopbackGatewayServer(handle) as srv:
        configured_translate.want('Gateway news item', 'en', kind='title')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
        monkeypatch.delenv('REBANG_TRANSLATE_API_KEY', raising=False)  # 仅配网关也可独立运行
        ds_calls = []
        monkeypatch.setattr(runner.OPENER, 'open', lambda req, timeout: ds_calls.append(req))

        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'])

    assert rc == 0
    assert len(srv.requests) == 1
    assert ds_calls == []
    captured = capsys.readouterr()
    assert gw_token not in captured.out
    assert gw_token not in captured.err
    summary = json.loads(captured.out)
    assert summary['done'] == 1
    assert summary['provider'] == 'ai-gateway'
    assert summary['gateway_model'] == 'flash-lite'
    assert summary['gateway_fallbacks'] == 0
    restored = Cache(configured_translate.path)
    entry = restored.get('Gateway news item', 'en')
    assert entry['zh'] == '网关新闻条目'
    assert entry['engine'] == 'ai-gateway:flash-lite'


def test_translate_gateway_429_budget_exceeded_auto_fallback_and_circuit_trip(configured_translate, monkeypatch, capsys):
    gw_token = 'gw-secret-429-token-xyz'
    ds_key = 'sk-deepseek-fallback-secret-9999'
    budget_payload = {
        'error': {
            'code': 'GATEWAY_BUDGET_EXCEEDED',
            'fallback_recommended': True,
            'fallback_provider': 'deepseek',
            'month': '2026-12',
            'alert_level': 'hit100',
            'debug_leak': f'Bearer {gw_token}',
        },
    }

    def handle(rec):
        assert 'thinking' not in rec['body']
        return 429, {}, budget_payload

    ds_requests = []

    def fake_deepseek_open(req, timeout):
        body = json.loads(req.data.decode('utf-8'))
        ds_requests.append((req.full_url, req.get_header('Authorization'), body))
        assert body['model'] == 'deepseek-flash'
        assert body['thinking'] == {'type': 'disabled'}
        items = json.loads(body['messages'][1]['content'])
        translated = {k: f'降级译文-{v}' for k, v in items.items()}
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(translated, ensure_ascii=False)}}],
            'usage': {'prompt_tokens': 15, 'completion_tokens': 8},
        }).encode('utf-8'))

    with _LoopbackGatewayServer(handle) as srv:
        configured_translate.want('Batch one headline', 'en', kind='title')
        configured_translate.want('Batch two headline', 'en', kind='title')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
        monkeypatch.setattr(runner.OPENER, 'open', fake_deepseek_open)

        # batch-items=1 forces 2 sequential batches -> batch 1 trips budget circuit, batch 2 goes straight to DeepSeek.
        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1', '--batch-items', '1'])

    assert rc == 0
    assert len(srv.requests) == 1  # 0 gateway retries + circuit tripped after budget 429
    assert len(ds_requests) == 2
    assert all(url == 'https://api.deepseek.com/chat/completions' for url, _, _ in ds_requests)
    assert all(auth == f'Bearer {ds_key}' for _, auth, _ in ds_requests)

    captured = capsys.readouterr()
    assert gw_token not in captured.out
    assert gw_token not in captured.err
    assert ds_key not in captured.out
    assert ds_key not in captured.err

    fallback_events = [json.loads(line) for line in captured.err.strip().splitlines() if line.strip()]
    assert len(fallback_events) == 1
    ev = fallback_events[0]
    assert ev['event'] == 'gateway_fallback'
    assert ev['component'] == 'translate'
    assert ev['reason'] == 'http_429_budget_exceeded'
    assert ev['http_status'] == 429
    assert ev['error_code'] == 'GATEWAY_BUDGET_EXCEEDED'
    assert ev['fallback_recommended'] is True
    assert ev['circuit_tripped'] is True

    summary = json.loads(captured.out)
    assert summary['done'] == 2
    assert summary['failed'] == 0
    assert summary['provider'] == 'ai-gateway+deepseek-fallback'
    assert summary['gateway_fallbacks'] == 1
    assert summary['gateway_fallback_reasons'] == {'http_429_budget_exceeded': 1}
    restored = Cache(configured_translate.path)
    assert restored.get('Batch one headline', 'en')['zh'] == '降级译文-Batch one headline'
    assert restored.get('Batch two headline', 'en')['zh'] == '降级译文-Batch two headline'
    assert restored.get('Batch one headline', 'en')['engine'] == 'openai-compatible:deepseek-flash'


@pytest.mark.parametrize('failure_mode', ['http_503', 'timeout', 'network'])
def test_translate_gateway_5xx_timeout_network_auto_fallback_no_leak(configured_translate, monkeypatch, capsys, failure_mode):
    gw_token = 'gw-token-transient-secret-555'
    ds_key = 'sk-deepseek-fallback-secret-9999'
    gw_attempts = []
    ds_attempts = []

    class FailingGatewayOpener:
        def open(self, req, timeout=None):
            gw_attempts.append(json.loads(req.data.decode('utf-8')))
            if failure_mode == 'http_503':
                raise urllib.error.HTTPError(
                    req.full_url, 503, 'Service Unavailable', {}, io.BytesIO(f'err {gw_token}'.encode())
                )
            if failure_mode == 'timeout':
                raise TimeoutError(f'timeout with {gw_token}')
            raise urllib.error.URLError(f'connection refused Bearer {gw_token}')

    def fake_deepseek_open(req, timeout):
        ds_attempts.append(json.loads(req.data.decode('utf-8')))
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"回退成功"}'}}],
            'usage': {'prompt_tokens': 11, 'completion_tokens': 4},
        }).encode('utf-8'))

    configured_translate.want('Transient failure item', 'en', kind='title')
    configured_translate.save()
    monkeypatch.setenv('REBANG_AI_GATEWAY_URL', 'https://ai-gw.kwinweng.com')
    monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
    monkeypatch.setattr(runner, 'opener_for_gateway', lambda cfg: FailingGatewayOpener())
    monkeypatch.setattr(runner.OPENER, 'open', fake_deepseek_open)

    rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'])

    assert rc == 0
    assert len(gw_attempts) == 1
    assert 'thinking' not in gw_attempts[0]
    assert len(ds_attempts) == 1
    assert ds_attempts[0]['thinking'] == {'type': 'disabled'}

    captured = capsys.readouterr()
    for stream in (captured.out, captured.err):
        assert gw_token not in stream
        assert ds_key not in stream
    summary = json.loads(captured.out)
    assert summary['done'] == 1
    assert summary['gateway_fallbacks'] == 1
    expected_reason = 'http_503' if failure_mode == 'http_503' else failure_mode
    assert summary['gateway_fallback_reasons'] == {expected_reason: 1}


@pytest.mark.parametrize(
    ('env_updates', 'forbidden_echo'),
    [
        ({'REBANG_AI_GATEWAY_URL': 'https://evil.example/v1/chat/completions', 'REBANG_AI_GATEWAY_TOKEN': 'gw-tok'}, 'evil.example'),
        ({'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com', 'REBANG_AI_GATEWAY_TOKEN': ''}, 'gw-tok'),
        ({'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com', 'REBANG_AI_GATEWAY_TOKEN': 'gw-tok',
          'REBANG_AI_GATEWAY_TRANSLATE_MODEL': 'sk-pasted-as-model'}, 'sk-pasted-as-model'),
    ],
)
def test_translate_invalid_gateway_config_exits_4_without_echo(configured_translate, monkeypatch, capsys, env_updates, forbidden_echo):
    for k, v in env_updates.items():
        if v == '':
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as stopped:
        runner.main(['--cache', str(configured_translate.path)])
    assert stopped.value.code == 4
    out = capsys.readouterr().out
    assert forbidden_echo not in out
    assert not configured_translate.path.exists()


def test_translate_segments_private_queue_gateway_fallback_preserves_isolation(configured_translate, monkeypatch, capsys, tmp_path):
    gw_token = 'gw-private-seg-token-001'
    store = RequestStore(tmp_path / 'var/rebang/translate-private/requests.sqlite3')
    segment = store.register_segment('Private segment source', 'en', 'zh')

    def handle(rec):
        return 429, {}, {'error': {'code': 'GATEWAY_BUDGET_EXCEEDED', 'fallback_recommended': True}}

    def fake_deepseek_open(req, timeout):
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"私有段回退译文"}'}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 6},
        }).encode('utf-8'))

    with _LoopbackGatewayServer(handle) as srv:
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
        monkeypatch.setattr(runner.OPENER, 'open', fake_deepseek_open)
        rc = runner.main(['--segments', '--cache', str(configured_translate.path), '--threads', '1'])

    assert rc == 0
    assert store.private_result(segment.key) == '私有段回退译文'
    assert not configured_translate.path.exists()
    captured = capsys.readouterr()
    assert '私有段回退译文' not in captured.out
    assert '私有段回退译文' not in captured.err
    assert gw_token not in captured.out
    assert gw_token not in captured.err


# ---------------------------------------------------------------------------
# 3. rebang/brief/generate.py gateway success + automatic fallback E2E
# ---------------------------------------------------------------------------

def test_brief_gateway_success_no_thinking_and_daily_lock(tmp_path, monkeypatch, capsys):
    gw_token = 'gw-brief-secret-token-777'
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    log_path = tmp_path / 'brief.jsonl'
    _write_synthetic_inputs(in_dir)

    def handle(rec):
        assert rec['path'] == '/v1/chat/completions'
        assert rec['authorization'] == f'Bearer {gw_token}'
        assert rec['body']['model'] == '3.8-flash'
        assert 'thinking' not in rec['body']
        payload = json.loads(rec['body']['messages'][1]['content'])
        content = json.dumps(_valid_mock_reply(payload), ensure_ascii=False)
        return 200, {}, {
            'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
            'usage': {'prompt_tokens': 500, 'completion_tokens': 320},
        }

    ds_calls = []
    monkeypatch.setattr(brief_gen.OPENER, 'open', lambda req, timeout: ds_calls.append(req))
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')

    with _LoopbackGatewayServer(handle) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': gw_token,
        }
        res1 = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=log_path,
            now=NOW,
            env=env,
        )
        # Same day second call must hit cache/lock without calling gateway again.
        res2 = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=log_path,
            now=NOW,
            env=env,
        )

    assert res1['status'] == 'ok'
    assert res1['provider'] == 'ai-gateway'
    assert res1['model'] == '3.8-flash'
    assert res2['status'] == 'cached'
    assert len(srv.requests) == 1
    assert ds_calls == []
    saved = json.loads((archive_dir / '2026-12-07.json').read_text(encoding='utf-8'))
    assert saved['model'] == '3.8-flash'
    assert gw_token not in log_path.read_text(encoding='utf-8')
    assert gw_token not in capsys.readouterr().err


@pytest.mark.parametrize('failure_mode', ['http_429_budget', 'http_502', 'timeout', 'network'])
def test_brief_gateway_auto_fallback_to_deepseek_preserves_gate_and_lock(tmp_path, monkeypatch, capsys, failure_mode):
    gw_token = 'gw-brief-fallback-token-888'
    ds_key = 'sk-brief-deepseek-key-888'
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    log_path = tmp_path / 'brief.jsonl'
    _write_synthetic_inputs(in_dir)

    gw_seen = []
    ds_seen = []

    class FailingBriefGatewayOpener:
        def open(self, req, timeout=None):
            gw_seen.append(json.loads(req.data.decode('utf-8')))
            if failure_mode == 'http_429_budget':
                body = json.dumps({
                    'error': {
                        'code': 'GATEWAY_BUDGET_EXCEEDED',
                        'fallback_recommended': True,
                        'detail': f'Bearer {gw_token}',
                    },
                }).encode('utf-8')
                raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', {}, io.BytesIO(body))
            if failure_mode == 'http_502':
                raise urllib.error.HTTPError(req.full_url, 502, 'Bad Gateway', {}, io.BytesIO(gw_token.encode()))
            if failure_mode == 'timeout':
                raise TimeoutError(f'timed out {gw_token}')
            raise urllib.error.URLError(f'conn reset {gw_token}')

    def fake_deepseek_open(req, timeout):
        body = json.loads(req.data.decode('utf-8'))
        ds_seen.append(body)
        assert body['model'] == 'deepseek-flash'
        assert body['thinking'] == {'type': 'disabled'}
        payload = json.loads(body['messages'][1]['content'])
        content = json.dumps(_valid_mock_reply(payload), ensure_ascii=False)
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
            'usage': {'prompt_tokens': 410, 'completion_tokens': 290},
        }).encode('utf-8'))

    monkeypatch.setattr(brief_gen, 'opener_for_gateway', lambda cfg: FailingBriefGatewayOpener())
    monkeypatch.setattr(brief_gen.OPENER, 'open', fake_deepseek_open)

    res = brief_gen.generate_brief(
        in_dir=in_dir,
        archive_dir=archive_dir,
        state_dir=state_dir,
        log_path=log_path,
        now=NOW,
        env={
            'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com',
            'REBANG_AI_GATEWAY_TOKEN': gw_token,
            'REBANG_TRANSLATE_API_KEY': ds_key,
        },
    )

    assert res['status'] == 'ok'
    assert res['provider'] == 'deepseek-fallback'
    assert res['model'] == 'deepseek-flash'
    assert res['gateway_model'] == '3.8-flash'
    assert len(gw_seen) == 1
    assert 'thinking' not in gw_seen[0]
    assert len(ds_seen) == 1
    assert (archive_dir / '2026-12-07.json').is_file()
    assert (state_dir / '2026-12-07.state.json').is_file()

    captured = capsys.readouterr()
    log_text = log_path.read_text(encoding='utf-8')
    state_text = (state_dir / '2026-12-07.state.json').read_text(encoding='utf-8')
    for blob in (captured.out, captured.err, log_text, state_text):
        assert gw_token not in blob
        assert ds_key not in blob

    fb = res['gateway_fallback']
    assert fb['event'] == 'gateway_fallback'
    assert fb['component'] == 'brief'
    if failure_mode == 'http_429_budget':
        assert fb['reason'] == 'http_429_budget_exceeded'
        assert fb['error_code'] == 'GATEWAY_BUDGET_EXCEEDED'
        assert fb['fallback_recommended'] is True
    elif failure_mode == 'http_502':
        assert fb['reason'] == 'http_502'
    else:
        assert fb['reason'] == failure_mode


@pytest.mark.parametrize(
    ('env_override', 'expected_reason', 'secret_marker'),
    [
        ({'REBANG_AI_GATEWAY_URL': 'https://evil.example', 'REBANG_AI_GATEWAY_TOKEN': 'gw-tok-secret'},
         'invalid_gateway_url', 'evil.example'),
        ({'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com'},
         'gateway_token_missing', 'ai-gw.kwinweng.com'),
        ({'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com', 'REBANG_AI_GATEWAY_TOKEN': 'gw-tok-secret',
          'REBANG_AI_GATEWAY_BRIEF_MODEL': 'gemini-nano-banana'},
         'invalid_gateway_model', 'gemini-nano-banana'),
    ],
)
def test_brief_invalid_gateway_config_degrades_with_exit_zero_and_keeps_daily_slot(
    tmp_path, monkeypatch, capsys, env_override, expected_reason, secret_marker
):
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    log_path = tmp_path / 'brief.jsonl'
    _write_synthetic_inputs(in_dir)

    for key in ('REBANG_AI_GATEWAY_URL', 'REBANG_AI_GATEWAY_TOKEN', 'REBANG_AI_GATEWAY_BRIEF_MODEL', 'REBANG_TRANSLATE_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    for key, val in env_override.items():
        monkeypatch.setenv(key, val)

    rc = brief_cli.main([
        '--in', str(in_dir),
        '--archive-dir', str(archive_dir),
        '--state-dir', str(state_dir),
        '--log', str(log_path),
        '--now', NOW.isoformat(),
    ])
    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload['status'] == 'degraded'
    assert payload['reason'] == expected_reason
    assert 'gw-tok-secret' not in out
    assert secret_marker not in payload['reason']
    assert not (state_dir / '2026-12-07.state.json').exists()  # 不占当日名额


# ---------------------------------------------------------------------------
# 4. tools/eval_translate_prompt_ab.py DeepSeek vs gateway comparison
# ---------------------------------------------------------------------------

def test_eval_compare_gateway_dry_run_and_url_rejection(monkeypatch, capsys):
    monkeypatch.delenv('REBANG_AI_GATEWAY_URL', raising=False)
    monkeypatch.delenv('REBANG_AI_GATEWAY_TRANSLATE_MODEL', raising=False)
    monkeypatch.setattr(
        urllib.request.OpenerDirector,
        'open',
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('dry-run must not make network calls')),
    )
    rc = ab.main(['--compare-gateway-dry-run'])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['mode'] == 'compare-gateway-dry-run'
    assert summary['network_calls'] == 0
    assert summary['deepseek']['has_thinking_field'] is True
    assert summary['gateway']['has_thinking_field'] is False
    assert summary['gateway']['api_url'] == 'https://ai-gw.kwinweng.com/v1/chat/completions'
    assert summary['gateway']['model'] == 'flash-lite'

    monkeypatch.setenv('REBANG_AI_GATEWAY_URL', 'https://evil.example')
    rc_bad = ab.main(['--compare-gateway-dry-run'])
    assert rc_bad == 2
    assert 'evil.example' not in capsys.readouterr().err


def test_eval_compare_offline_outputs_metrics_and_p95():
    good_json = json.dumps(_valid_batch_payload(''), ensure_ascii=False)
    bad_gate_json = json.dumps(_valid_batch_payload('', bad_idiom_for_3=True), ensure_ascii=False)
    broken_json = '{"1": "截断未闭合'

    result = ab.compare_offline_outputs(
        ab.SYNTHETIC_SAMPLES,
        deepseek_responses=[
            {'content': bad_gate_json, 'latency_ms': 420.0},
            {'content': good_json, 'latency_ms': 510.0},
            {'content': broken_json, 'latency_ms': 680.0},
        ],
        gateway_responses=[
            {'content': good_json, 'latency_ms': 180.0},
            {'content': good_json, 'latency_ms': 240.0},
            {'content': good_json, 'latency_ms': 310.0},
        ],
    )
    ds = result['deepseek']['summary']
    gw_s = result['gateway']['summary']
    assert ds['json_valid_rate'] == round(2 / 3, 4)
    assert gw_s['json_valid_rate'] == 1.0
    assert gw_s['chinese_gate_pass_rate'] == 1.0
    assert ds['chinese_gate_pass_rate'] < gw_s['chinese_gate_pass_rate']
    assert ds['p95_latency_ms'] == 680.0
    assert gw_s['p95_latency_ms'] == 310.0
    assert result['delta']['p95_latency_ms'] == -370.0


def test_eval_compare_gateway_live_fake_transport_repeats_and_zero_secret_leak(tmp_path):
    ds_secret = 'sk-eval-ds-secret-123456'
    gw_secret = 'gw-eval-token-secret-654321'
    ds_seen = []
    gw_seen = []

    class FakeOpener:
        def __init__(self, sink, delay_s, *, bad_idiom=False):
            self.sink = sink
            self.delay_s = delay_s
            self.bad_idiom = bad_idiom

        def open(self, req, timeout=None):
            body = json.loads(req.data.decode('utf-8'))
            self.sink.append((req.full_url, req.get_header('Authorization'), body))
            time.sleep(self.delay_s)
            content = json.dumps(_valid_batch_payload('', bad_idiom_for_3=self.bad_idiom), ensure_ascii=False)
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
                'usage': {'prompt_tokens': 1100, 'completion_tokens': 700},
            }).encode('utf-8'))

    out_path = tmp_path / 'compare-gw.json'
    summary = ab.run_gateway_compare(
        out_path,
        repeats=2,
        seed=99,
        deepseek_api_key=ds_secret,
        gateway_url='https://ai-gw.kwinweng.com',
        gateway_token=gw_secret,
        gateway_model='flash-lite',
        deepseek_opener=FakeOpener(ds_seen, 0.01, bad_idiom=True),
        gateway_opener=FakeOpener(gw_seen, 0.002, bad_idiom=False),
    )

    assert len(ds_seen) == 2
    assert len(gw_seen) == 2
    assert all('thinking' in b for _, _, b in ds_seen)
    assert all('thinking' not in b for _, _, b in gw_seen)
    assert all(u == 'https://ai-gw.kwinweng.com/v1/chat/completions' for u, _, _ in gw_seen)
    assert all(a == f'Bearer {gw_secret}' for _, a, _ in gw_seen)

    assert summary['deepseek_summary']['json_valid_rate'] == 1.0
    assert summary['gateway_summary']['json_valid_rate'] == 1.0
    assert summary['deepseek_summary']['chinese_gate_pass_rate'] == 0.9
    assert summary['gateway_summary']['chinese_gate_pass_rate'] == 1.0
    assert summary['gateway_summary']['p95_latency_ms'] > 0
    assert summary['deepseek_summary']['p95_latency_ms'] > 0

    report_text = out_path.read_text(encoding='utf-8')
    blind_text = (tmp_path / 'compare-gw.blind.md').read_text(encoding='utf-8')
    for blob in (report_text, blind_text, json.dumps(summary)):
        assert ds_secret not in blob
        assert gw_secret not in blob


def test_translate_gateway_429_without_deepseek_key_marks_refused_and_no_leak(configured_translate, monkeypatch, capsys):
    gw_token = 'gw-only-mode-429-secret'
    configured_translate.want('Needs translation', 'en', kind='title')
    configured_translate.save()
    monkeypatch.delenv('REBANG_TRANSLATE_API_KEY', raising=False)

    def handle(rec):
        return 429, {}, {'error': {'code': 'GATEWAY_BUDGET_EXCEEDED', 'fallback_recommended': True}}

    with _LoopbackGatewayServer(handle) as srv:
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'])

    assert rc == 2
    captured = capsys.readouterr()
    assert gw_token not in captured.out
    assert gw_token not in captured.err
    summary = json.loads(captured.out)
    assert summary['refused'] == 1
    assert summary['stopped'] == 'request refused'
    fb_event = json.loads(captured.err.strip().splitlines()[-1])
    assert fb_event['fallback_available'] is False
    assert fb_event['to_provider'] == 'none'


def test_brief_gateway_rejects_english_pollution_and_redirects_without_leak(tmp_path, monkeypatch, capsys):
    gw_token = 'gw-brief-redteam-token-302'
    in_dir = tmp_path / 'in'
    archive_dir = tmp_path / 'archive'
    state_dir = tmp_path / 'state'
    log_path = tmp_path / 'brief.jsonl'
    _write_synthetic_inputs(in_dir)

    # 1) Gateway returns 302 redirect -> must refuse immediately, never follow, never leak token.
    def handle_redirect(rec):
        return 302, {'Location': f'http://127.0.0.1:{srv.port}/stolen'}, b''

    ds_calls = []
    monkeypatch.setattr(brief_gen.OPENER, 'open', lambda req, timeout: ds_calls.append(req))
    with _LoopbackGatewayServer(handle_redirect) as srv:
        res = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=log_path,
            now=NOW,
            env={
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': gw_token,
                'REBANG_TRANSLATE_API_KEY': 'sk-ds-should-not-be-called',
            },
        )
    assert res['status'] == 'degraded'
    assert res['reason'] == 'redirect forbidden'
    assert len(srv.requests) == 1
    assert ds_calls == []
    assert not (archive_dir / '2026-12-07.json').exists()
    assert gw_token not in log_path.read_text(encoding='utf-8')
    assert gw_token not in capsys.readouterr().err

    # 2) Gateway returns untranslated English -> blocked by chinese publication gate, never archived.
    def handle_english(rec):
        payload = json.loads(rec['body']['messages'][1]['content'])
        bad = _valid_mock_reply(payload)
        bad['overview'] = 'Pure English sentence one. Pure English sentence two. Pure English sentence three.'
        return 200, {}, {
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(bad)}}],
            'usage': {'prompt_tokens': 200, 'completion_tokens': 100},
        }

    with _LoopbackGatewayServer(handle_english) as srv2:
        res2 = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=log_path,
            now=NOW,
            force=True,
            env={
                'REBANG_AI_GATEWAY_URL': srv2.base_url,
                'REBANG_AI_GATEWAY_TOKEN': gw_token,
            },
        )
    assert res2['status'] == 'degraded'
    assert 'chinese gate' in (res2['reason'] or '')
    assert not (archive_dir / '2026-12-07.json').exists()


def test_eval_compare_gateway_blocks_secret_echo_and_redirects(tmp_path):
    ds_secret = 'sk-eval-ds-redteam-111'
    gw_secret = 'gw-eval-token-redteam-222'

    # 1) Redirect on gateway must raise RedirectForbiddenError before writing report.
    class RedirectOpener:
        def open(self, req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 307, 'Temporary Redirect', {}, io.BytesIO(b''))

    class OkOpener:
        def open(self, req, timeout=None):
            content = json.dumps(_valid_batch_payload(''), ensure_ascii=False)
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
                'usage': {'prompt_tokens': 900, 'completion_tokens': 600},
            }).encode('utf-8'))

    with pytest.raises(ab.RedirectForbiddenError):
        ab.run_gateway_compare(
            tmp_path / 'redir.json',
            deepseek_api_key=ds_secret,
            gateway_url='https://ai-gw.kwinweng.com',
            gateway_token=gw_secret,
            deepseek_opener=OkOpener(),
            gateway_opener=RedirectOpener(),
        )
    assert not (tmp_path / 'redir.json').exists()

    # 2) Malicious gateway echoing gw_secret inside translation text must be refused before write.
    class EchoGatewayOpener:
        def open(self, req, timeout=None):
            data = _valid_batch_payload('')
            data['1'] = f'泄漏令牌 {gw_secret} 的译文'
            return io.BytesIO(json.dumps({
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(data, ensure_ascii=False)}}],
                'usage': {'prompt_tokens': 900, 'completion_tokens': 600},
            }).encode('utf-8'))

    with pytest.raises(ab.SecurityViolationError, match='API secret'):
        ab.run_gateway_compare(
            tmp_path / 'echo-gw.json',
            deepseek_api_key=ds_secret,
            gateway_url='https://ai-gw.kwinweng.com',
            gateway_token=gw_secret,
            deepseek_opener=OkOpener(),
            gateway_opener=EchoGatewayOpener(),
        )
    assert not (tmp_path / 'echo-gw.json').exists()
    assert not (tmp_path / 'echo-gw.blind.md').exists()

