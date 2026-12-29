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
    if expected_loopback:
        with pytest.raises(gw.GatewayConfigError):
            gw.validate_gateway_url(raw_url)
        url, is_loopback = gw.validate_gateway_url(raw_url, allow_loopback=True)
    else:
        url, is_loopback = gw.validate_gateway_url(raw_url)
    assert url == expected_url
    assert is_loopback is expected_loopback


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

        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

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

        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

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
        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1', '--batch-items', '1'], allow_loopback=True)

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
        rc = runner.main(['--segments', '--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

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
        assert rec['body']['max_tokens'] == brief_gen.GATEWAY_BRIEF_MAX_TOKENS == 8192
        assert rec['body']['reasoning_effort'] == 'low'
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
            allow_loopback=True,
        )
        # Same day second call must hit cache/lock without calling gateway again.
        res2 = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=log_path,
            now=NOW,
            env=env,
            allow_loopback=True,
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
        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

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
            allow_loopback=True,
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
            allow_loopback=True,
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


# ---------------------------------------------------------------------------
# 5. GPT R1 Blocker Regressions (B1 zero echo, B2 prod ban loopback, B3 deep JSON)
# ---------------------------------------------------------------------------

def test_b1_unknown_error_code_finish_reason_usage_and_bad_bracket_url_never_echo(
    configured_translate, tmp_path, monkeypatch, capsys
):
    marker = 'SYN_SECRET_MARK_987654'

    # (a) 429 error.code carrying synthetic secret marker -> dropped (None), zero echo in translate & brief.
    def handle_429_marker(rec):
        return 429, {}, {'error': {'code': marker, 'fallback_recommended': True}}

    def fake_ds_translate(req, timeout):
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"安全回退"}'}}],
            'usage': {'prompt_tokens': 9, 'completion_tokens': 4, 'extra_leak': marker},
        }).encode('utf-8'))

    with _LoopbackGatewayServer(handle_429_marker) as srv:
        configured_translate.want('Marker test translate', 'en', kind='title')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', marker)
        monkeypatch.setattr(runner.OPENER, 'open', fake_ds_translate)
        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

    assert rc == 0
    captured = capsys.readouterr()
    usage_log = (tmp_path / 'var/rebang/logs/deepseek-usage.jsonl').read_text(encoding='utf-8')
    for blob in (captured.out, captured.err, usage_log):
        assert marker not in blob
    ev = json.loads(captured.err.strip().splitlines()[-1])
    assert ev['error_code'] is None

    # (b) 200 response with marker inside finish_reason -> normalized to 'finish unexpected', zero echo in translate.
    def handle_bad_finish(rec):
        return 200, {}, {
            'choices': [{'finish_reason': marker, 'message': {'content': ''}}],
            'usage': {'prompt_tokens': 5, 'leak': marker},
        }

    with _LoopbackGatewayServer(handle_bad_finish) as srv2:
        configured_translate.want('Bad finish item', 'en', kind='title')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv2.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', marker)
        rc2 = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

    assert rc2 == 2
    captured2 = capsys.readouterr()
    usage_log2 = (tmp_path / 'var/rebang/logs/deepseek-usage.jsonl').read_text(encoding='utf-8')
    for blob in (captured2.out, captured2.err, usage_log2):
        assert marker not in blob
    summary2 = json.loads(captured2.out)
    assert 'finish unexpected' in summary2['errors']

    # (c) Brief: 429 error.code=marker + DeepSeek fallback usage dict with extra string & bool fields -> sanitized.
    in_dir = tmp_path / 'brief-in'
    archive_dir = tmp_path / 'brief-archive'
    state_dir = tmp_path / 'brief-state'
    brief_log = tmp_path / 'brief.jsonl'
    _write_synthetic_inputs(in_dir)

    def fake_ds_brief(req, timeout):
        payload = json.loads(json.loads(req.data.decode('utf-8'))['messages'][1]['content'])
        content = json.dumps(_valid_mock_reply(payload), ensure_ascii=False)
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
            'usage': {
                'prompt_tokens': 321,
                'completion_tokens': marker,
                'debug_secret': marker,
                'total_tokens': True,
                'completion_tokens_details': {'reasoning_tokens': 0, 'note': marker},
            },
        }).encode('utf-8'))

    monkeypatch.setattr(brief_gen.OPENER, 'open', fake_ds_brief)
    with _LoopbackGatewayServer(handle_429_marker) as srv3:
        res = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=brief_log,
            now=NOW,
            env={
                'REBANG_AI_GATEWAY_URL': srv3.base_url,
                'REBANG_AI_GATEWAY_TOKEN': marker,
                'REBANG_TRANSLATE_API_KEY': 'sk-ds-b1-test',
            },
            allow_loopback=True,
        )
    assert res['status'] == 'ok'
    assert res['usage'] == {'prompt_tokens': 321, 'reasoning_tokens': 0}
    assert res['gateway_fallback']['error_code'] is None
    cap3 = capsys.readouterr()
    for blob in (
        cap3.out,
        cap3.err,
        json.dumps(res, ensure_ascii=False),
        brief_log.read_text(encoding='utf-8'),
        (state_dir / '2026-12-07.state.json').read_text(encoding='utf-8'),
    ):
        assert marker not in blob

    # (d) Brief: 200 finish_reason=marker -> 'finish unexpected', zero echo in state/log/stderr/stdout.
    with _LoopbackGatewayServer(handle_bad_finish) as srv4:
        res_bad = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=brief_log,
            now=NOW,
            force=True,
            env={
                'REBANG_AI_GATEWAY_URL': srv4.base_url,
                'REBANG_AI_GATEWAY_TOKEN': marker,
            },
            allow_loopback=True,
        )
    assert res_bad['status'] == 'degraded'
    assert res_bad['reason'] == 'finish unexpected'
    cap4 = capsys.readouterr()
    for blob in (
        cap4.out,
        cap4.err,
        json.dumps(res_bad, ensure_ascii=False),
        brief_log.read_text(encoding='utf-8'),
        (state_dir / '2026-12-07.state.json').read_text(encoding='utf-8'),
    ):
        assert marker not in blob

    # (e) Malformed IPv6 bracket URL containing marker -> caught cleanly without exception chain or echo.
    bad_bracket_url = f'https://[{marker}]/v1/chat/completions'
    with pytest.raises(gw.GatewayConfigError) as exc_info:
        gw.validate_gateway_url(bad_bracket_url)
    assert exc_info.value.code == 'invalid_gateway_url'
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert marker not in str(exc_info.value)

    monkeypatch.setenv('REBANG_AI_GATEWAY_URL', bad_bracket_url)
    monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', marker)
    with pytest.raises(SystemExit) as stopped:
        runner.main(['--cache', str(configured_translate.path)])
    assert stopped.value.code == 4
    cap5 = capsys.readouterr()
    assert marker not in cap5.out
    assert marker not in cap5.err

    res_url = brief_gen.generate_brief(
        in_dir=in_dir,
        archive_dir=tmp_path / 'brief-archive-2',
        state_dir=tmp_path / 'brief-state-2',
        log_path=tmp_path / 'brief-2.jsonl',
        now=NOW,
        env={'REBANG_AI_GATEWAY_URL': bad_bracket_url, 'REBANG_AI_GATEWAY_TOKEN': marker},
    )
    assert res_url['status'] == 'degraded'
    assert res_url['reason'] == 'invalid_gateway_url'
    assert marker not in json.dumps(res_url, ensure_ascii=False)
    assert marker not in (tmp_path / 'brief-2.jsonl').read_text(encoding='utf-8')

    rc_eval = ab.main(['--compare-gateway-dry-run'])
    assert rc_eval == 2
    cap6 = capsys.readouterr()
    assert marker not in cap6.out
    assert marker not in cap6.err


def test_b2_production_entrypoints_reject_loopback_before_sending(configured_translate, tmp_path, monkeypatch, capsys):
    def handle(rec):
        raise AssertionError('production entrypoint must never send request to loopback')

    with _LoopbackGatewayServer(handle) as srv:
        loopback_urls = (
            srv.base_url,
            f'http://localhost:{srv.port}',
            f'http://[::1]:{srv.port}',
        )
        for lb_url in loopback_urls:
            # 1) translate_deepseek.py default production entrypoint rejects loopback
            configured_translate.want('Must not leak to local listener', 'en', kind='title')
            configured_translate.save()
            monkeypatch.setenv('REBANG_AI_GATEWAY_URL', lb_url)
            monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', 'gw-prod-secret')
            with pytest.raises(SystemExit) as stopped:
                runner.main(['--cache', str(configured_translate.path), '--threads', '1'])
            assert stopped.value.code == 4
            assert json.loads(capsys.readouterr().out)['error'] == 'invalid_gateway_url'

            # 2) rebang.brief production entrypoint rejects loopback without consuming daily slot
            in_dir = tmp_path / 'in-b2'
            _write_synthetic_inputs(in_dir)
            state_dir = tmp_path / 'state-b2'
            rc_brief = brief_cli.main([
                '--in', str(in_dir),
                '--archive-dir', str(tmp_path / 'arch-b2'),
                '--state-dir', str(state_dir),
                '--log', str(tmp_path / 'brief-b2.jsonl'),
                '--now', NOW.isoformat(),
            ])
            assert rc_brief == 0
            brief_out = json.loads(capsys.readouterr().out)
            assert brief_out['status'] == 'degraded'
            assert brief_out['reason'] == 'invalid_gateway_url'
            assert not (state_dir / '2026-12-07.state.json').exists()

            # 3) eval_translate_prompt_ab.py --compare-gateway-live rejects loopback before any network call
            out_eval = tmp_path / 'eval-b2.json'
            monkeypatch.setenv('DEEPSEEK_API_KEY', 'sk-eval-b2-secret')
            rc_eval = ab.main(['--compare-gateway-live', '--out', str(out_eval)])
            assert rc_eval == 2
            assert not out_eval.exists()
            capsys.readouterr()

    assert srv.requests == []


@pytest.mark.parametrize('status_code', [429, 503])
def test_b3_deeply_nested_json_error_body_does_not_block_fallback(
    configured_translate, tmp_path, monkeypatch, capsys, status_code
):
    deep_nested = ('[' * 1100 + ']' * 1100).encode('utf-8')
    assert len(deep_nested) == 2200

    # Unit check on classifier directly
    http_err = urllib.error.HTTPError(
        'https://ai-gw.kwinweng.com/v1/chat/completions',
        status_code,
        'Error',
        {},
        io.BytesIO(deep_nested),
    )
    decision = gw.classify_gateway_http_error(http_err)
    assert decision.should_fallback is True
    assert decision.http_status == status_code
    assert decision.error_code is None

    # 1) Translate endpoint: gateway returns 429/503 + 1100-level nested JSON -> DeepSeek called exactly once.
    def handle_deep(rec):
        return status_code, {'Content-Type': 'application/json'}, deep_nested

    ds_translate_calls = []

    def fake_ds_translate(req, timeout):
        ds_translate_calls.append(req.full_url)
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"深嵌套回退译文"}'}}],
            'usage': {'prompt_tokens': 12, 'completion_tokens': 5},
        }).encode('utf-8'))

    with _LoopbackGatewayServer(handle_deep) as srv_t:
        configured_translate.want('Deep nested fallback test', 'en', kind='title')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv_t.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', 'gw-deep-token')
        monkeypatch.setattr(runner.OPENER, 'open', fake_ds_translate)
        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

    assert rc == 0
    assert len(srv_t.requests) == 1
    assert len(ds_translate_calls) == 1
    assert Cache(configured_translate.path).get('Deep nested fallback test', 'en')['zh'] == '深嵌套回退译文'
    capsys.readouterr()

    # 2) Brief endpoint: gateway returns 429/503 + 1100-level nested JSON -> DeepSeek called exactly once.
    in_dir = tmp_path / f'in-b3-{status_code}'
    archive_dir = tmp_path / f'arch-b3-{status_code}'
    state_dir = tmp_path / f'state-b3-{status_code}'
    log_path = tmp_path / f'brief-b3-{status_code}.jsonl'
    _write_synthetic_inputs(in_dir)
    ds_brief_calls = []

    def fake_ds_brief(req, timeout):
        ds_brief_calls.append(req.full_url)
        payload = json.loads(json.loads(req.data.decode('utf-8'))['messages'][1]['content'])
        content = json.dumps(_valid_mock_reply(payload), ensure_ascii=False)
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
            'usage': {'prompt_tokens': 300, 'completion_tokens': 200},
        }).encode('utf-8'))

    monkeypatch.setattr(brief_gen.OPENER, 'open', fake_ds_brief)
    with _LoopbackGatewayServer(handle_deep) as srv_b:
        res = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=archive_dir,
            state_dir=state_dir,
            log_path=log_path,
            now=NOW,
            env={
                'REBANG_AI_GATEWAY_URL': srv_b.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-deep-token',
                'REBANG_TRANSLATE_API_KEY': 'sk-ds-deep-fallback',
            },
            allow_loopback=True,
        )

    assert res['status'] == 'ok'
    assert res['provider'] == 'deepseek-fallback'
    assert len(srv_b.requests) == 1
    assert len(ds_brief_calls) == 1
    assert (archive_dir / '2026-12-07.json').is_file()
    capsys.readouterr()


def test_brief_gateway_finish_length_fallback_and_failure_observability(tmp_path, monkeypatch, capsys):
    """回归测试：3.8-flash 网关发 reasoning_effort=low + max_tokens=8192；若仍 finish length，
    有 DeepSeek key 自动回退成功，无 key 或其他网关错误须如实记录 provider/model/usage 且零密钥回显。
    """
    gw_token = 'gw-finish-length-secret-999'
    ds_key = 'sk-finish-length-ds-secret-999'
    usage_secret = 'RAW_SECRET_IN_USAGE_MUST_NOT_ECHO'
    in_dir = tmp_path / 'in'
    _write_synthetic_inputs(in_dir)

    def handle_finish_length(rec):
        assert rec['body']['model'] == '3.8-flash'
        assert rec['body']['max_tokens'] == 8192
        assert rec['body']['reasoning_effort'] == 'low'
        assert 'thinking' not in rec['body']
        return 200, {}, {
            'choices': [{'finish_reason': 'length', 'message': {'content': '{"short_lead":"截断'}}],
            'usage': {
                'prompt_tokens': 10200,
                'completion_tokens': 4096,
                'completion_tokens_details': {'reasoning_tokens': 3200},
                'debug_echo': usage_secret,
            },
        }

    # Case 1: with DeepSeek key -> gateway finish_reason=length triggers DeepSeek fallback and writes archive.
    arch1, state1, log1 = tmp_path / 'arch1', tmp_path / 'state1', tmp_path / 'brief1.jsonl'
    ds_calls = []

    def fake_ds_open(req, timeout):
        body = json.loads(req.data.decode('utf-8'))
        ds_calls.append(body)
        assert body['model'] == 'deepseek-flash'
        assert body['thinking'] == {'type': 'disabled'}
        payload = json.loads(body['messages'][1]['content'])
        content = json.dumps(_valid_mock_reply(payload), ensure_ascii=False)
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
            'usage': {'prompt_tokens': 410, 'completion_tokens': 290},
        }).encode('utf-8'))

    monkeypatch.setattr(brief_gen.OPENER, 'open', fake_ds_open)
    with _LoopbackGatewayServer(handle_finish_length) as srv:
        res1 = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=arch1,
            state_dir=state1,
            log_path=log1,
            now=NOW,
            env={
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': gw_token,
                'REBANG_TRANSLATE_API_KEY': ds_key,
            },
            allow_loopback=True,
        )

    assert res1['status'] == 'ok'
    assert res1['provider'] == 'deepseek-fallback'
    assert res1['model'] == 'deepseek-flash'
    assert res1['gateway_model'] == '3.8-flash'
    assert res1['gateway_fallback']['reason'] == 'finish_length'
    assert res1['gateway_fallback']['http_status'] == 200
    assert len(ds_calls) == 1
    assert (arch1 / '2026-12-07.json').is_file()
    cap1 = capsys.readouterr()
    for blob in (cap1.out, cap1.err, log1.read_text(encoding='utf-8')):
        assert gw_token not in blob
        assert ds_key not in blob
        assert usage_secret not in blob

    # Case 2: without DeepSeek key -> degrades cleanly with accurate gateway model/provider and sanitized usage.
    arch2, state2, log2 = tmp_path / 'arch2', tmp_path / 'state2', tmp_path / 'brief2.jsonl'
    with _LoopbackGatewayServer(handle_finish_length) as srv2:
        res2 = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=arch2,
            state_dir=state2,
            log_path=log2,
            now=NOW,
            env={
                'REBANG_AI_GATEWAY_URL': srv2.base_url,
                'REBANG_AI_GATEWAY_TOKEN': gw_token,
            },
            allow_loopback=True,
        )

    assert res2['status'] == 'degraded'
    assert res2['reason'] == 'finish length'
    assert res2['provider'] == 'ai-gateway'
    assert res2['model'] == '3.8-flash'
    assert res2['usage'] == {'prompt_tokens': 10200, 'completion_tokens': 4096, 'reasoning_tokens': 3200}
    assert res2['gateway_fallback']['fallback_available'] is False
    cap2 = capsys.readouterr()
    for blob in (cap2.out, cap2.err, log2.read_text(encoding='utf-8')):
        assert gw_token not in blob
        assert usage_secret not in blob

    # Case 3: non-fallback gateway error (content_filter) still logs accurate provider/model/usage (not deepseek-flash).
    arch3, state3, log3 = tmp_path / 'arch3', tmp_path / 'state3', tmp_path / 'brief3.jsonl'

    def handle_content_filter(rec):
        return 200, {}, {
            'choices': [{'finish_reason': 'content_filter', 'message': {'content': ''}}],
            'usage': {'prompt_tokens': 9000, 'completion_tokens': 12},
        }

    with _LoopbackGatewayServer(handle_content_filter) as srv3:
        res3 = brief_gen.generate_brief(
            in_dir=in_dir,
            archive_dir=arch3,
            state_dir=state3,
            log_path=log3,
            now=NOW,
            env={
                'REBANG_AI_GATEWAY_URL': srv3.base_url,
                'REBANG_AI_GATEWAY_TOKEN': gw_token,
                'REBANG_TRANSLATE_API_KEY': ds_key,
            },
            allow_loopback=True,
        )

    assert res3['status'] == 'degraded'
    assert res3['reason'] == 'finish content_filter'
    assert res3['provider'] == 'ai-gateway'
    assert res3['model'] == '3.8-flash'
    assert res3['usage'] == {'prompt_tokens': 9000, 'completion_tokens': 12}
    capsys.readouterr()


# ---------------------------------------------------------------------------
# 8. item:1096 GatewayClient max_tokens <= 8192 clamp & truncation safety
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ('n_chars', 'expected_max_tokens'),
    [
        (100, 2048),
        (1000, 3024),
        (3500, 8024),
        (3584, 8192),
        (3585, 8192),
        (7658, 8192),
        (184606, 8192),
    ],
)
def test_gateway_client_max_tokens_clamped_to_8192_and_preserves_below_3584(n_chars, expected_max_tokens):
    cfg = gw.GatewayConfig(
        url='https://ai-gw.kwinweng.com/v1/chat/completions',
        token='gw-synthetic-max-tokens-check',
        model='3.8-flash',
    )
    client = runner.GatewayClient(cfg, timeout=30)
    body = client.build_body({'1': 'x' * n_chars}, n_chars)
    assert gw.GATEWAY_MAX_OUTPUT_TOKENS == 8192
    assert body['max_tokens'] == expected_max_tokens
    assert body['max_tokens'] <= gw.GATEWAY_MAX_OUTPUT_TOKENS
    assert 'thinking' not in body


@pytest.mark.parametrize(
    ('n_chars', 'expected_max_tokens'),
    [
        (100, 2048),
        (3584, 8192),
        (3585, 8194),
        (7658, 16340),
        (184606, 65536),
    ],
)
def test_direct_deepseek_max_tokens_unchanged_for_long_texts(monkeypatch, n_chars, expected_max_tokens):
    seen_bodies = []

    def fake_open(req, timeout):
        body = json.loads(req.data.decode('utf-8'))
        seen_bodies.append(body)
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"合成译文"}'}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 4},
        }).encode('utf-8'))

    monkeypatch.setattr(runner.OPENER, 'open', fake_open)
    ds = runner.DeepSeek('https://api.deepseek.com/chat/completions', 'deepseek-flash', 'sk-synthetic', 'none', 30)
    translations, _ = ds.call(['a' * n_chars])
    assert translations == ['合成译文']
    assert len(seen_bodies) == 1
    assert seen_bodies[0]['max_tokens'] == expected_max_tokens
    assert seen_bodies[0]['thinking'] == {'type': 'disabled'}


def test_gateway_auto_fallback_to_deepseek_long_text_params_and_ceilings(configured_translate, monkeypatch, capsys):
    """长文（7658 字符）网关发 max_tokens=8192，遇 503 自动降级 DeepSeek 后沿用 DeepSeek 65536 上限（16340）。"""
    gw_token = 'gw-synthetic-long-fallback-token'
    long_text = 'L' * 7658

    def handle_gateway(rec):
        mt = rec['body'].get('max_tokens')
        if type(mt) is not int or mt <= 0 or mt > 8192:
            return 400, {}, {'error': {'code': 'INVALID_MAX_TOKENS', 'message': 'max_tokens > 8192'}}
        return 503, {}, {'error': {'code': 'UPSTREAM_UNAVAILABLE'}}

    ds_bodies = []

    def fake_deepseek_open(req, timeout):
        body = json.loads(req.data.decode('utf-8'))
        ds_bodies.append(body)
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"降级长文译文"}'}}],
            'usage': {'prompt_tokens': 2000, 'completion_tokens': 1200},
        }).encode('utf-8'))

    with _LoopbackGatewayServer(handle_gateway) as srv:
        configured_translate.want(long_text, 'en', kind='body')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
        monkeypatch.setattr(runner.OPENER, 'open', fake_deepseek_open)

        rc = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)

    assert rc == 0
    assert len(srv.requests) == 1
    assert srv.requests[0]['body']['max_tokens'] == 8192
    assert 'thinking' not in srv.requests[0]['body']
    assert len(ds_bodies) == 1
    assert ds_bodies[0]['model'] == 'deepseek-flash'
    assert ds_bodies[0]['max_tokens'] == 16340
    assert ds_bodies[0]['thinking'] == {'type': 'disabled'}
    summary = json.loads(capsys.readouterr().out)
    assert summary['done'] == 1
    assert summary['gateway_fallbacks'] == 1
    assert Cache(configured_translate.path).get(long_text, 'en')['zh'] == '降级长文译文'


def test_long_text_truncated_finish_length_never_saved_or_retried(configured_translate, monkeypatch, capsys):
    """超长文（25000 字符）按 max_tokens=8192 发送后遇 finish_reason=length 截断：绝不存半截译文、落 unknown 且不重发。"""
    gw_token = 'gw-synthetic-truncation-token'
    long_text = 'W' * 25000

    def handle_gateway(rec):
        mt = rec['body'].get('max_tokens')
        if type(mt) is not int or mt <= 0 or mt > 8192:
            return 400, {}, {'error': {'code': 'INVALID_MAX_TOKENS', 'message': 'max_tokens > 8192'}}
        return 200, {}, {
            'choices': [{'finish_reason': 'length', 'message': {'content': '{"1":"这是超长文被截断的前半段译文尚未闭合'}}],
            'usage': {'prompt_tokens': 6500, 'completion_tokens': 8192},
        }

    with _LoopbackGatewayServer(handle_gateway) as srv:
        configured_translate.want(long_text, 'en', kind='body')
        configured_translate.save()
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', gw_token)
        monkeypatch.delenv('REBANG_TRANSLATE_API_KEY', raising=False)

        rc1 = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)
        summary1 = json.loads(capsys.readouterr().out)

        # Second run must not reclaim or re-bill the truncated unknown row.
        rc2 = runner.main(['--cache', str(configured_translate.path), '--threads', '1'], allow_loopback=True)
        summary2 = json.loads(capsys.readouterr().out)

    assert rc1 == 2
    assert len(srv.requests) == 1
    assert srv.requests[0]['body']['max_tokens'] == 8192
    assert summary1['done'] == 0
    assert summary1['failed'] == 1
    assert summary1['requests'] == 1
    assert summary1['errors'] == {'missing item': 1}
    assert Cache(configured_translate.path).get(long_text, 'en') is None

    store = RequestStore(runner.Path(runner.REPO) / 'var/rebang/translate-private/requests.sqlite3')
    rkey = runner.row_request_key({'src': long_text, 'src_lang': 'en'})
    assert store.state(rkey).status == 'unknown'
    assert store.state(rkey).version == 2
    assert store.private_result(rkey) is None

    assert rc2 == 0
    assert summary2['selected'] == 0
    assert summary2['requests'] == 0
    assert len(srv.requests) == 1




