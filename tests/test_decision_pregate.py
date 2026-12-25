"""Offline unit, integration, and loopback E2E tests for Step 3 decision-2 pre-gate (item:968)."""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from rebang import ai_gateway as gw
from rebang.bloggers import common as blogger_common
from rebang.bloggers import run as blogger_run
from rebang.bloggers import subscriptions as blogger_subs
from rebang.contract import schema
from rebang.ingest import core as ingest_core
from rebang.translate import Cache, Translator
from rebang.translate import pregate as pg


class _LoopbackDecisionServer:
    """Real local loopback HTTP server for /v1/decisions E2E tests (0 public network calls)."""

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
                try:
                    self.wfile.write(encoded)
                except BrokenPipeError:
                    pass

            def do_GET(self):
                with parent._lock:
                    parent.requests.append({
                        'method': 'GET',
                        'path': self.path,
                        'authorization': self.headers.get('Authorization'),
                    })
                self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args):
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


def _decision_response(noul: float, choice: str, *, total_tokens: int = 350) -> dict:
    return {
        'answers': {
            'worth_translating': {
                'type': 'noul',
                'noul': noul,
                'confidence': noul,
            },
            'noise_category': {
                'type': 'choice',
                'choice': choice,
                'confidence': 0.95,
                'probabilities': {
                    'substantive': 0.95 if choice == 'substantive' else 0.01,
                    'ad_promo': 0.95 if choice == 'ad_promo' else 0.01,
                    'teaser_notice': 0.95 if choice == 'teaser_notice' else 0.02,
                    'chatter_spam': 0.95 if choice == 'chatter_spam' else 0.02,
                },
            },
        },
        'usage': {
            'total_tokens': total_tokens,
            'total_input_tokens': total_tokens,
            'input_tokens_by_modality': [{'modality': 'text', 'tokens': total_tokens}],
            'total_output_tokens': 0,
        },
    }


def _news_item(
    item_id: str = 'mit-news-ai:1001',
    *,
    source_id: str = 'mit-news-ai',
    source_name: str = 'MIT News AI',
    channel: str = 'tech-ai',
    lang: str = 'en',
    title: str = 'New Rust compiler backend cuts build times by 40%',
    summary: str = 'Detailed engineering benchmarks showing parallel MIR codegen improvements.',
    body: str = '',
    url: str = 'https://example.org/rust-backend',
) -> dict:
    return {
        'id': item_id,
        'kind': 'news',
        'source_id': source_id,
        'source_name': source_name,
        'channel': channel,
        'title': title,
        'summary': summary,
        'body': body,
        'url': url,
        'published_at': '2026-12-25T08:00:00+08:00',
        'fetched_at': '2026-12-25T09:00:00+08:00',
        'lang': lang,
        'translated': False,
        'web_body_source': 'summary',
    }


def _blogger_item(
    item_id: str = 'x-karpathy:2001',
    *,
    platform: str = 'x',
    handle: str = 'karpathy',
    lang: str = 'en',
    title: str = 'Check out our 50% off Black Friday coupon code!',
    summary: str = 'Limited time sponsor deal, use code SAVE50 today only.',
    body: str = 'Limited time sponsor deal, use code SAVE50 today only.',
    url: str = 'https://x.com/karpathy/status/2001',
) -> dict:
    return {
        'id': item_id,
        'kind': 'post',
        'source_id': f'{platform}-{handle}',
        'source_name': handle,
        'title': title,
        'summary': summary,
        'body': body,
        'url': url,
        'published_at': '2026-12-25T08:00:00+08:00',
        'fetched_at': '2026-12-25T09:00:00+08:00',
        'lang': lang,
        'translated': False,
        'blogger': {
            'platform': platform,
            'handle': handle,
            'display_name': 'Andrej Karpathy',
        },
    }


# ---------------------------------------------------------------------------
# 1. ai_gateway /v1/decisions & decision-2 contract and security tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ('raw_url', 'expected_url', 'expected_loopback'),
    [
        ('https://ai-gw.kwinweng.com', 'https://ai-gw.kwinweng.com/v1/decisions', False),
        ('https://ai-gw.kwinweng.com/', 'https://ai-gw.kwinweng.com/v1/decisions', False),
        ('https://ai-gw.kwinweng.com:443', 'https://ai-gw.kwinweng.com/v1/decisions', False),
        ('https://ai-gw.kwinweng.com/v1/decisions', 'https://ai-gw.kwinweng.com/v1/decisions', False),
        ('https://ai-gw.kwinweng.com/v1/chat/completions', 'https://ai-gw.kwinweng.com/v1/decisions', False),
        ('http://127.0.0.1:18422', 'http://127.0.0.1:18422/v1/decisions', True),
        ('http://127.0.0.1:18422/v1/decisions', 'http://127.0.0.1:18422/v1/decisions', True),
        ('http://localhost:18422', 'http://localhost:18422/v1/decisions', True),
        ('http://[::1]:18422', 'http://[::1]:18422/v1/decisions', True),
    ],
)
def test_validate_decision_url_accepts_official_and_loopback(raw_url, expected_url, expected_loopback):
    if expected_loopback:
        with pytest.raises(gw.GatewayConfigError):
            gw.validate_decision_url(raw_url)
        url, is_loopback = gw.validate_decision_url(raw_url, allow_loopback=True)
    else:
        url, is_loopback = gw.validate_decision_url(raw_url)
    assert url == expected_url
    assert is_loopback is expected_loopback


@pytest.mark.parametrize(
    'bad_url',
    [
        'http://ai-gw.kwinweng.com/v1/decisions',
        'https://evil.example/v1/decisions',
        'https://ai-gw.kwinweng.com.evil.com/v1/decisions',
        'https://user:pass@ai-gw.kwinweng.com/v1/decisions',
        'https://ai-gw.kwinweng.com:8443/v1/decisions',
        'https://ai-gw.kwinweng.com/v1/other',
        'https://ai-gw.kwinweng.com/../secret',
        'https://ai-gw.kwinweng.com/v1/decisions?next=https://evil.example',
        'https://ai-gw.kwinweng.com/v1/decisions#frag',
        'http://169.254.169.254/v1/decisions',
        'file:///etc/passwd',
        'https://ai-gw.kwinweng.com\r\nX-Injected: 1',
    ],
)
def test_validate_decision_url_rejects_invalid_without_echo(bad_url):
    with pytest.raises(gw.GatewayConfigError) as exc_info:
        gw.validate_decision_url(bad_url)
    assert exc_info.value.code == 'invalid_gateway_url'
    assert bad_url.strip() not in str(exc_info.value)


def test_chat_and_decision_model_and_path_whitelists_stay_isolated():
    assert gw.validate_decision_model('decision-2') == 'decision-2'
    with pytest.raises(gw.GatewayConfigError) as exc_chat:
        gw.validate_gateway_model('decision-2')
    assert exc_chat.value.code == 'invalid_gateway_model'
    assert 'decision-2' not in str(exc_chat.value)

    for bad in ('flash-lite', '3.8-flash', 'deepseek-flash', 'gw-secret-leaked-here', ''):
        with pytest.raises(gw.GatewayConfigError) as exc_dec:
            gw.validate_decision_model(bad)
        assert exc_dec.value.code == 'invalid_gateway_model'
        if bad:
            assert bad not in str(exc_dec.value)

    # Chat endpoint still rejects /v1/decisions so existing /v1/chat/completions behavior is untouched.
    with pytest.raises(gw.GatewayConfigError):
        gw.validate_gateway_url('https://ai-gw.kwinweng.com/v1/decisions')


def test_validate_decision_usage_and_chat_sanitize_usage_unchanged():
    raw_chat = {
        'total_tokens': 567,
        'total_input_tokens': 567,
        'total_output_tokens': 0,
        'prompt_tokens': 100,
        'secret_echo': 'Bearer leaked-token',
        'completion_tokens': -5,
    }
    # Existing chat sanitize_usage remains unchanged (does not add decision-only fields).
    assert gw.sanitize_usage(raw_chat) == {
        'prompt_tokens': 100,
        'total_tokens': 567,
    }
    # Strict decision usage accepts exact ints in [0, 2^53 - 1].
    assert gw.validate_decision_usage({
        'total_tokens': 0,
        'total_input_tokens': 0,
        'total_output_tokens': 0,
    }) == {'total_tokens': 0, 'total_input_tokens': 0, 'total_output_tokens': 0}
    max_safe = (1 << 53) - 1
    assert gw.validate_decision_usage({
        'total_tokens': max_safe,
        'total_input_tokens': max_safe,
        'total_output_tokens': 0,
    }) == {'total_tokens': max_safe, 'total_input_tokens': max_safe, 'total_output_tokens': 0}


def test_post_gateway_decisions_payload_and_response_cap_loopback(monkeypatch):
    token = 'gw-decision-secret-token-alpha'
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:9')

    def handle(rec):
        assert rec['path'] == '/v1/decisions'
        assert rec['authorization'] == f'Bearer {token}'
        body = rec['body']
        assert set(body.keys()) == {'model', 'input', 'questions'}
        assert body['model'] == 'decision-2'
        assert 'reasoning' not in body and 'thinking' not in body
        assert set(body['questions'].keys()) == {'worth_translating', 'noise_category'}
        assert set(body['questions']['worth_translating'].keys()) == {'type', 'instructions'}
        assert set(body['questions']['noise_category'].keys()) == {'type', 'instructions', 'criteria'}
        return 200, {}, _decision_response(0.91, 'substantive', total_tokens=360)

    with _LoopbackDecisionServer(handle) as srv:
        cfg = gw.resolve_decision_gateway_config(
            {'REBANG_AI_GATEWAY_URL': srv.base_url, 'REBANG_AI_GATEWAY_TOKEN': token},
            allow_loopback=True,
        )
        assert cfg is not None
        answers, usage = gw.post_gateway_decisions(
            cfg,
            input_text=pg.build_decision_input(_news_item()),
            questions=pg.DECISION_QUESTIONS,
            timeout=5.0,
        )
    assert answers['worth_translating']['noul'] == pytest.approx(0.91)
    assert answers['noise_category']['choice'] == 'substantive'
    assert usage == {'total_tokens': 360, 'total_input_tokens': 360, 'total_output_tokens': 0}

    # Response size limit (> MAX_RESPONSE_BYTES) must raise GatewayDecisionError('response_too_large').
    monkeypatch.setattr(gw, 'MAX_RESPONSE_BYTES', 64)
    with _LoopbackDecisionServer(lambda _rec: (200, {}, _decision_response(0.91, 'substantive'))) as srv2:
        cfg2 = gw.resolve_decision_gateway_config(
            {'REBANG_AI_GATEWAY_URL': srv2.base_url, 'REBANG_AI_GATEWAY_TOKEN': token},
            allow_loopback=True,
        )
        assert cfg2 is not None
        with pytest.raises(gw.GatewayDecisionError) as exc_big:
            gw.post_gateway_decisions(
                cfg2,
                input_text=pg.build_decision_input(_news_item()),
                questions=pg.DECISION_QUESTIONS,
            )
        assert exc_big.value.reason == 'response_too_large'


# ---------------------------------------------------------------------------
# 2. Input template, dual-condition verdict, dedupe cache, and modes
# ---------------------------------------------------------------------------

def test_build_decision_input_format_and_300_char_excerpt_truncation():
    long_summary = ('word ' * 100).strip()
    assert len(long_summary) > 300
    item = _news_item(
        source_name='Cloudflare\nBlog',
        channel='tech',
        lang='en',
        url='https://blog.cloudflare.com/post',
        title='Inside\nWorkers Runtime',
        summary=long_summary,
    )
    rendered = pg.build_decision_input(item)
    lines = rendered.splitlines()
    assert len(lines) == 5
    assert lines[0] == 'Source: Cloudflare Blog (tech)'
    assert lines[1] == 'Lang: en'
    assert lines[2] == 'URL: https://blog.cloudflare.com/post'
    assert lines[3] == 'Title: Inside Workers Runtime'
    assert lines[4].startswith('Excerpt: ')
    assert len(lines[4].removeprefix('Excerpt: ')) == 300


@pytest.mark.parametrize(
    ('noul', 'choice', 'expected_noise'),
    [
        (0.0, 'ad_promo', True),
        (0.3499, 'ad_promo', True),
        (0.12, 'teaser_notice', True),
        (0.20, 'chatter_spam', True),
        # Boundary: noul == 0.35 MUST pass
        (0.35, 'ad_promo', False),
        (0.35, 'teaser_notice', False),
        (0.35, 'chatter_spam', False),
        # Conservative dual condition: substantive MUST pass even when noul < 0.35
        (0.10, 'substantive', False),
        (0.0, 'substantive', False),
        # High noul passes regardless of choice
        (0.85, 'ad_promo', False),
        (0.96, 'substantive', False),
    ],
)
def test_dual_condition_verdict_boundaries(noul, choice, expected_noise):
    answers = _decision_response(noul, choice)['answers']
    parsed_noul, parsed_choice, is_noise = pg.parse_decision_answers(answers)
    assert parsed_noul == pytest.approx(noul)
    assert parsed_choice == choice
    assert is_noise is expected_noise


@pytest.mark.parametrize('bad_noul', [float('nan'), float('inf'), float('-inf')])
def test_parse_decision_answers_rejects_non_finite_noul(bad_noul):
    answers = {
        'worth_translating': {'type': 'noul', 'noul': bad_noul},
        'noise_category': {'type': 'choice', 'choice': 'ad_promo'},
    }
    with pytest.raises(ValueError, match='malformed_response'):
        pg.parse_decision_answers(answers)


def test_mode_resolution_defaults_to_off_and_rejects_unknown_safely():
    assert pg.resolve_pregate_mode({}) == 'off'
    assert pg.resolve_pregate_mode({'REBANG_DECISION_PREGATE_MODE': ''}) == 'off'
    assert pg.resolve_pregate_mode({'REBANG_DECISION_PREGATE_MODE': 'SHADOW'}) == 'shadow'
    assert pg.resolve_pregate_mode({'REBANG_DECISION_PREGATE_MODE': ' enforce '}) == 'enforce'
    assert pg.resolve_pregate_mode({'REBANG_DECISION_PREGATE_MODE': 'invalid-mode'}) == 'off'


def test_dedupe_cache_persists_across_runs_and_forbids_tgdb(tmp_path):
    with pytest.raises(ValueError, match='forbidden_path'):
        pg.DecisionPreGateCache(tmp_path / 'tg.db')
    with pytest.raises(ValueError, match='forbidden_path'):
        pg.DecisionPreGateCache(tmp_path / 'requests.sqlite3')

    cache_file = tmp_path / 'decision-pregate-cache.json'
    calls = []

    def fake_post(cfg, *, input_text, questions, timeout):
        calls.append(input_text)
        return (
            _decision_response(0.08, 'ad_promo')['answers'],
            {'total_tokens': 340, 'total_input_tokens': 340, 'total_output_tokens': 0},
        )

    cfg = gw.GatewayConfig(
        url='https://ai-gw.kwinweng.com/v1/decisions',
        token='gw-secret-xyz',
        model='decision-2',
    )
    item = _news_item(title='Sponsored: Save 50% on cloud hosting today')

    # Run 1 in shadow mode: calls gateway, caches verdict, does NOT skip.
    gate1 = pg.DecisionPreGate(
        mode='shadow',
        config=cfg,
        cache=pg.DecisionPreGateCache(cache_file),
        post_fn=fake_post,
    )
    v1 = gate1.evaluate(item)
    gate1.save()
    assert v1.skip is False
    assert v1.action == 'shadow_noise'
    assert v1.is_noise is True
    assert v1.noise_category == 'ad_promo'
    assert v1.cache_hit is False
    assert len(calls) == 1
    assert cache_file.is_file()
    raw_cache_text = cache_file.read_text(encoding='utf-8')
    assert 'gw-secret-xyz' not in raw_cache_text
    assert 'Save 50%' not in raw_cache_text  # no raw article text stored

    # Run 2 in enforce mode (new process/instance): hits dedupe cache, 0 gateway calls, skips!
    gate2 = pg.DecisionPreGate(
        mode='enforce',
        config=cfg,
        cache=pg.DecisionPreGateCache(cache_file),
        post_fn=fake_post,
    )
    v2 = gate2.evaluate(item)
    assert v2.skip is True
    assert v2.action == 'skip'
    assert v2.noise_category == 'ad_promo'
    assert v2.cache_hit is True
    assert len(calls) == 1  # zero extra gateway calls


def test_corrupt_dedupe_cache_recovers_fail_open(tmp_path):
    cache_file = tmp_path / 'decision-pregate-cache.json'
    cache_file.write_text('{not valid json!!!', encoding='utf-8')
    cache = pg.DecisionPreGateCache(cache_file)
    assert cache.entries == {}


# ---------------------------------------------------------------------------
# 3. Entry-point integration: ingest, bloggers.common, bloggers.subscriptions, bloggers.run
# ---------------------------------------------------------------------------

def test_ingest_apply_translation_three_modes_zh_and_cache_skips(tmp_path):
    token = 'gw-ingest-secret-token'
    calls = []

    def handle(rec):
        calls.append(rec)
        title_line = next(ln for ln in rec['body']['input'].splitlines() if ln.startswith('Title:'))
        if 'Sponsor' in title_line:
            return 200, {}, _decision_response(0.12, 'ad_promo')
        return 200, {}, _decision_response(0.92, 'substantive')

    with _LoopbackDecisionServer(handle) as srv:
        env_base = {'REBANG_AI_GATEWAY_URL': srv.base_url, 'REBANG_AI_GATEWAY_TOKEN': token}

        # 1) off mode: 0 gateway calls, everything enters pending queue.
        tr_off = Translator(engine='cache', cache=Cache(tmp_path / 'off' / 'cache.json'))
        noise_off = _news_item('mit-news-ai:1', title='Sponsor: Buy our widgets')
        gate_off = pg.DecisionPreGate.from_env({**env_base, 'REBANG_DECISION_PREGATE_MODE': 'off'}, allow_loopback=True)
        ingest_core.apply_translation(
            [noise_off],
            (tr_off.translate_detailed, tr_off.engine, tr_off.save),
            cache=tmp_path / 'off',
            pregate=gate_off,
        )
        assert len(calls) == 0
        assert len(tr_off.cache.pending) > 0

        # 2) shadow mode: calls gateway, logs & caches, does NOT block translation queue.
        log_file = tmp_path / 'shadow.jsonl'
        tr_shadow = Translator(engine='cache', cache=Cache(tmp_path / 'shadow' / 'cache.json'))
        noise_shadow = _news_item('mit-news-ai:2', title='Sponsor: Limited discount deal')
        zh_item = _news_item('mit-news-ai:3', lang='zh-CN', title='中文科技深度报道', summary='这是一篇中文文章。')
        cached_item = _news_item('mit-news-ai:4', title='Already cached article', summary='Already cached summary.')
        tr_shadow.cache.put(cached_item['title'], 'en', '已缓存文章标题', 'test')
        tr_shadow.cache.put(cached_item['summary'], 'en', '已缓存文章摘要', 'test')
        gate_shadow = pg.DecisionPreGate.from_env(
            {**env_base, 'REBANG_DECISION_PREGATE_MODE': 'shadow'},
            cache_path=tmp_path / 'shadow' / 'pregate.json',
            log_path=log_file,
            allow_loopback=True,
        )
        ingest_core.apply_translation(
            [noise_shadow, zh_item, cached_item],
            (tr_shadow.translate_detailed, tr_shadow.engine, tr_shadow.save),
            cache=tmp_path / 'shadow',
            pregate=gate_shadow,
        )
        # Only noise_shadow should trigger gateway; zh_item and cached_item skipped with 0 calls.
        assert len(calls) == 1
        assert 'translation_skipped_reason' not in noise_shadow
        assert any(rec['src'] == noise_shadow['title'] for rec in tr_shadow.cache.pending.values())
        assert cached_item['translated'] is True
        log_text = log_file.read_text(encoding='utf-8')
        assert token not in log_text
        assert '"action": "shadow_noise"' in log_text

        # 3) enforce mode: blocks noise from pending.json, preserves item & URL, tags noise_category;
        #    substantive passes normally!
        tr_enf = Translator(engine='cache', cache=Cache(tmp_path / 'enforce' / 'cache.json'))
        noise_enf = _news_item('mit-news-ai:5', title='Sponsor: Buy crypto casino tokens', url='https://example.org/ad')
        good_enf = _news_item('mit-news-ai:6', title='Linux kernel 7.0 scheduler benchmarks', url='https://example.org/kernel')
        gate_enf = pg.DecisionPreGate.from_env(
            {**env_base, 'REBANG_DECISION_PREGATE_MODE': 'enforce'},
            cache_path=tmp_path / 'enforce' / 'pregate.json',
            allow_loopback=True,
        )
        ingest_core.apply_translation(
            [noise_enf, good_enf],
            (tr_enf.translate_detailed, tr_enf.engine, tr_enf.save),
            cache=tmp_path / 'enforce',
            pregate=gate_enf,
        )
        assert len(calls) == 3  # +2 (noise_enf + good_enf)
        # Noise item kept intact, not translated, not in pending.json, tagged with noise_category.
        assert noise_enf['translated'] is False
        assert 'translation' not in noise_enf
        assert noise_enf['url'] == 'https://example.org/ad'
        assert noise_enf['title'] == 'Sponsor: Buy crypto casino tokens'
        assert noise_enf['translation_skipped_reason'] == 'ad_promo'
        assert schema.validate_item(noise_enf) == []
        pending_srcs = {rec['src'] for rec in tr_enf.cache.pending.values()}
        assert noise_enf['title'] not in pending_srcs
        assert good_enf['title'] in pending_srcs
        assert 'translation_skipped_reason' not in good_enf

        # Second hourly poll with same noise item: hits dedupe cache, 0 extra gateway calls!
        ingest_core.apply_translation(
            [noise_enf],
            (tr_enf.translate_detailed, tr_enf.engine, tr_enf.save),
            cache=tmp_path / 'enforce',
            pregate=pg.DecisionPreGate.from_env(
                {**env_base, 'REBANG_DECISION_PREGATE_MODE': 'enforce'},
                cache_path=tmp_path / 'enforce' / 'pregate.json',
                allow_loopback=True,
            ),
        )
        assert len(calls) == 3
        assert noise_enf['translation_skipped_reason'] == 'ad_promo'


def test_bloggers_apply_translation_and_translate_preview_enforce_and_cache_skip(tmp_path):
    token = 'gw-blogger-secret'
    calls = []

    def handle(rec):
        calls.append(rec)
        return 200, {}, _decision_response(0.11, 'teaser_notice')

    with _LoopbackDecisionServer(handle) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': token,
            'REBANG_DECISION_PREGATE_MODE': 'enforce',
        }
        tr = Translator(engine='cache', cache=Cache(tmp_path / 'cache.json'))
        gate = pg.DecisionPreGate.from_env(env, cache_path=tmp_path / 'pregate.json', allow_loopback=True)

        # 1) bloggers.common.apply_translation enforces noise skip
        post = _blogger_item('x-karpathy:10', title='Podcast teaser: new episode next Friday!')
        blogger_common.apply_translation(post, tr, pregate=gate)
        assert post['translated'] is False
        assert post['translation_skipped_reason'] == 'teaser_notice'
        assert post['url'] == 'https://x.com/karpathy/status/2001'
        assert schema.validate_item(post) == []
        assert len(tr.cache.pending) == 0
        assert len(calls) == 1

        # 2) Already-cached post skips pregate completely (0 extra calls)
        cached_post = _blogger_item(
            'x-karpathy:11',
            title='Cached technical thread',
            summary='Cached summary text',
            body='Cached body text',
        )
        tr.cache.put(cached_post['title'], 'en', '已缓存技术帖标题', 'test')
        tr.cache.put(cached_post['summary'], 'en', '已缓存技术帖摘要', 'test')
        tr.cache.put(cached_post['body'], 'en', '已缓存技术帖正文', 'test')
        blogger_common.apply_translation(cached_post, tr, pregate=gate)
        assert cached_post['translated'] is True
        assert len(calls) == 1

        # 3) subscriptions.translate_preview enforces noise skip on fresh item
        preview_post = _blogger_item(
            'blog-demo:12',
            platform='blog',
            handle='demo',
            title='Hiring notice: join our team this quarter',
            summary='We are hiring across engineering and marketing roles.',
            body='',
            url='https://demo.example/hiring',
        )
        out = blogger_subs.translate_preview(preview_post, 'low_priority', translator=tr, cache=tr.cache, pregate=gate)
        assert out['translated'] is False
        assert out['translation_skipped_reason'] == 'teaser_notice'
        assert out['url'] == 'https://demo.example/hiring'
        assert len(tr.cache.pending) == 0
        assert len(calls) == 2

        # 4) subscriptions.translate_preview with translator=None (read-only cache backfill) NEVER calls gateway
        readonly_post = _blogger_item(
            'blog-demo:13',
            platform='blog',
            handle='demo',
            title='Uncached older preview item',
            summary='Should not trigger gateway during read-only backfill.',
            body='',
            url='https://demo.example/old',
        )
        out_ro = blogger_subs.translate_preview(readonly_post, 'low_priority', translator=None, cache=tr.cache, pregate=gate)
        assert out_ro['translated'] is False
        assert 'translation_skipped_reason' not in out_ro
        assert len(calls) == 2

        # 5) subscriptions.translate_preview with native_chinese skips gateway
        zh_preview = _blogger_item(
            'blog-demo:14',
            platform='blog',
            handle='demo',
            lang='zh',
            title='中文原创技术周刊',
            summary='原生中文无需翻译。',
            body='',
        )
        blogger_subs.translate_preview(zh_preview, 'native_chinese', translator=tr, cache=tr.cache, pregate=gate)
        assert len(calls) == 2


def test_bloggers_run_skips_quote_and_comments_for_enforced_noise(tmp_path, monkeypatch):
    tr = Translator(engine='cache', cache=Cache(tmp_path / 'cache.json'))
    noise_item = _blogger_item(
        'x-karpathy:3001',
        title='gm everyone lol',
        summary='gm everyone lol',
        body='gm everyone lol',
    )
    noise_item['blogger']['quote'] = {'handle': 'someone', 'text': 'Quoted English text that should also be skipped'}
    noise_item['blogger']['comments'] = [{'handle': 'user1', 'text': 'English reply that should also be skipped'}]

    calls = []

    def fake_post(cfg, *, input_text, questions, timeout):
        calls.append(input_text)
        return (
            _decision_response(0.05, 'chatter_spam')['answers'],
            {'total_tokens': 330, 'total_input_tokens': 330, 'total_output_tokens': 0},
        )

    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/decisions', token='gw-tok', model='decision-2')
    gate = pg.DecisionPreGate(
        mode='enforce',
        config=cfg,
        cache=pg.DecisionPreGateCache(tmp_path / 'pregate.json'),
        post_fn=fake_post,
    )

    monkeypatch.setattr(
        blogger_run,
        'load_bloggers',
        lambda: {'platforms': [{'id': 'x', 'name': 'X', 'accounts': [{'handle': 'karpathy', 'name': 'Karpathy'}]}]},
    )
    monkeypatch.setattr(
        blogger_run,
        '_platform_x',
        lambda platform, http, fetched_at, opts, sleep, now: (
            [{'handle': 'karpathy', 'name': 'Karpathy', 'status': 'ok', 'count': 1}],
            [{**noise_item, 'fetched_at': fetched_at}],
        ),
    )

    opts = blogger_run.Options(translator=tr, pause=0)
    opts.pregate = gate
    env = blogger_run.run(platform_ids=('x',), http=lambda _u: b'', opts=opts, sleep=lambda _s: None)
    assert len(calls) == 1
    assert len(env['items']) == 1
    assert env['items'][0]['translation_skipped_reason'] == 'chatter_spam'
    assert env['items'][0]['translated'] is False
    assert len(tr.cache.pending) == 0


# ---------------------------------------------------------------------------
# 4. Strict Fail-Open, 0 Retries, Redirect Block, Circuit Breaker, Redaction
# ---------------------------------------------------------------------------

def test_fail_open_missing_or_invalid_credentials_trips_circuit_and_redacts(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger='rebang.translate.pregate')

    # Missing URL -> fail-open, trips circuit on first item.
    gate_no_url = pg.DecisionPreGate.from_env(
        {'REBANG_DECISION_PREGATE_MODE': 'enforce'},
        cache_path=tmp_path / 'c1.json',
    )
    v1 = gate_no_url.evaluate(_news_item('hn:m1'))
    v2 = gate_no_url.evaluate(_news_item('hn:m2'))
    assert v1.skip is False and v1.action == 'fail_open' and v1.reason == 'missing_credentials'
    assert v1.circuit_tripped is True
    assert v2.skip is False and v2.action == 'circuit_open'

    # Invalid model containing a secret-like string -> fail-open, never echoes raw value.
    secret_like = 'sk-leaked-model-secret-123456'
    gate_bad_model = pg.DecisionPreGate.from_env(
        {
            'REBANG_DECISION_PREGATE_MODE': 'enforce',
            'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com',
            'REBANG_AI_GATEWAY_TOKEN': 'gw-real-token-secret',
            'REBANG_AI_GATEWAY_DECISION_MODEL': secret_like,
        },
        cache_path=tmp_path / 'c2.json',
    )
    v3 = gate_bad_model.evaluate(_news_item('hn:m3'))
    assert v3.skip is False and v3.action == 'fail_open' and v3.reason == 'invalid_gateway_model'
    assert secret_like not in caplog.text
    assert 'gw-real-token-secret' not in caplog.text


@pytest.mark.parametrize('redirect_code', [301, 302, 303, 307, 308])
def test_redirect_blocked_zero_retries_fail_open_and_no_secret_leak(tmp_path, caplog, redirect_code):
    token = 'gw-redirect-must-not-leak-99999'
    caplog.set_level(logging.INFO, logger='rebang.translate.pregate')

    def handle(_rec):
        return redirect_code, {'Location': f'http://127.0.0.1:{srv.port}/stolen'}, b''

    with _LoopbackDecisionServer(handle) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': token,
            },
            cache_path=tmp_path / 'pregate.json',
            allow_loopback=True,
        )
        verdict = gate.evaluate(_news_item('hn:redir'))

    assert verdict.skip is False
    assert verdict.action == 'fail_open'
    assert verdict.reason == 'redirect_forbidden'
    assert len(srv.requests) == 1  # 0 redirects followed, 0 retries
    assert srv.requests[0]['path'] == '/v1/decisions'
    assert token not in caplog.text


@pytest.mark.parametrize(
    ('status', 'body', 'expected_reason'),
    [
        (429, {'error': {'code': 'GATEWAY_BUDGET_EXCEEDED', 'fallback_recommended': True}}, 'http_429_budget_exceeded'),
        (429, {'error': {'code': 'RATE_LIMIT_EXCEEDED'}}, 'http_429'),
        (503, {'error': {'code': 'GATEWAY_BUDGET_EXCEEDED'}}, 'http_503'),
    ],
)
def test_first_429_or_budget_exceeded_trips_in_process_circuit_immediately(tmp_path, status, body, expected_reason):
    token = 'gw-429-secret-token'

    with _LoopbackDecisionServer(lambda _rec: (status, {}, body)) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': token,
            },
            cache_path=tmp_path / 'pregate.json',
            allow_loopback=True,
        )
        v1 = gate.evaluate(_news_item('hn:b1', title='First item hits budget'))
        v2 = gate.evaluate(_news_item('hn:b2', title='Second item skips gateway'))
        v3 = gate.evaluate(_news_item('hn:b3', title='Third item skips gateway'))

    assert len(srv.requests) == 1  # 0 retries, circuit opened on 1st occurrence
    assert v1.skip is False and v1.action == 'fail_open' and v1.reason == expected_reason and v1.circuit_tripped is True
    assert v2.skip is False and v2.action == 'circuit_open' and v2.circuit_tripped is True
    assert v3.skip is False and v3.action == 'circuit_open' and v3.circuit_tripped is True
    assert gate.stats['gateway_calls'] == 1
    assert gate.stats['circuit_open'] == 2


def test_consecutive_three_5xx_trips_circuit_and_200_resets_streak(tmp_path):
    token = 'gw-5xx-secret-token'
    seq = iter([
        (502, {}, {'error': {'code': 'BAD_GATEWAY'}}),
        (503, {}, {'error': {'code': 'SERVICE_UNAVAILABLE'}}),
        (200, {}, _decision_response(0.90, 'substantive')),  # resets streak!
        (500, {}, b'internal error'),
        (502, {}, b'bad gateway'),
        (503, {}, b'service unavailable'),  # 3rd consecutive -> trips!
        (200, {}, _decision_response(0.05, 'ad_promo')),  # never called
    ])

    with _LoopbackDecisionServer(lambda _rec: next(seq)) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': token,
            },
            cache_path=tmp_path / 'pregate.json',
            allow_loopback=True,
        )
        verdicts = [
            gate.evaluate(_news_item(f'hn:s{i}', title=f'Article title {i}'))
            for i in range(7)
        ]

    assert len(srv.requests) == 6
    assert verdicts[0].action == 'fail_open' and verdicts[0].circuit_tripped is False
    assert verdicts[1].action == 'fail_open' and verdicts[1].circuit_tripped is False
    assert verdicts[2].action == 'pass' and verdicts[2].skip is False
    assert verdicts[3].action == 'fail_open' and verdicts[3].circuit_tripped is False
    assert verdicts[4].action == 'fail_open' and verdicts[4].circuit_tripped is False
    assert verdicts[5].action == 'fail_open' and verdicts[5].circuit_tripped is True
    assert verdicts[6].action == 'circuit_open' and verdicts[6].skip is False


def test_timeout_and_network_errors_fail_open_with_zero_retries_and_trip_after_three(tmp_path):
    token = 'gw-timeout-secret'
    release = threading.Event()

    def slow_handler(_rec):
        release.wait(timeout=2.0)
        return 200, {}, _decision_response(0.05, 'ad_promo')

    try:
        with _LoopbackDecisionServer(slow_handler) as srv:
            gate = pg.DecisionPreGate.from_env(
                {
                    'REBANG_DECISION_PREGATE_MODE': 'enforce',
                    'REBANG_AI_GATEWAY_URL': srv.base_url,
                    'REBANG_AI_GATEWAY_TOKEN': token,
                },
                cache_path=tmp_path / 'pregate.json',
                timeout=0.08,
                allow_loopback=True,
            )
            v1 = gate.evaluate(_news_item('hn:t1', title='Slow request 1'))
            assert v1.skip is False and v1.action == 'fail_open' and v1.reason == 'timeout'
            assert len(srv.requests) == 1  # 0 retries
    finally:
        release.set()

    # Closed local port -> network error x3 trips circuit, 4th item never opens socket.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    closed_port = sock.getsockname()[1]
    sock.close()

    gate_net = pg.DecisionPreGate.from_env(
        {
            'REBANG_DECISION_PREGATE_MODE': 'enforce',
            'REBANG_AI_GATEWAY_URL': f'http://127.0.0.1:{closed_port}',
            'REBANG_AI_GATEWAY_TOKEN': token,
        },
        cache_path=tmp_path / 'pregate2.json',
        timeout=1.0,
        allow_loopback=True,
    )
    n_verdicts = [gate_net.evaluate(_news_item(f'hn:n{i}', title=f'Net err {i}')) for i in range(4)]
    assert all(v.skip is False for v in n_verdicts)
    assert n_verdicts[2].circuit_tripped is True
    assert n_verdicts[3].action == 'circuit_open'
    assert gate_net.stats['gateway_calls'] == 3


@pytest.mark.parametrize(
    'payload',
    [
        b'not-json-at-all',
        [],
        {},
        {'answers': {}},
        {'answers': {'worth_translating': {'noul': True}, 'noise_category': {'choice': 'ad_promo'}}},
        {'answers': {'worth_translating': {'noul': 1.5}, 'noise_category': {'choice': 'ad_promo'}}},
        {'answers': {'worth_translating': {'noul': -0.1}, 'noise_category': {'choice': 'ad_promo'}}},
        {'answers': {'worth_translating': {'noul': '0.1'}, 'noise_category': {'choice': 'ad_promo'}}},
        {'answers': {'worth_translating': {'noul': 0.1}, 'noise_category': {'choice': 'unknown_cat'}}},
    ],
)
def test_malformed_200_responses_fail_open_and_are_never_cached(tmp_path, payload):
    token = 'gw-malformed-secret'
    cache_file = tmp_path / 'pregate.json'

    with _LoopbackDecisionServer(lambda _rec: (200, {}, payload)) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': token,
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        verdict = gate.evaluate(_news_item('hn:bad', title='Malformed response test'))
        gate.save()

    assert verdict.skip is False
    assert verdict.action == 'fail_open'
    assert verdict.reason == 'malformed_response'
    assert not cache_file.exists()  # malformed result must never be persisted to dedupe cache


def test_non_200_4xx_fails_open_and_redacts_secrets_in_logs(tmp_path, caplog):
    token = 'gw-401-super-secret-token'
    log_file = tmp_path / 'pregate.jsonl'
    caplog.set_level(logging.INFO, logger='rebang.translate.pregate')

    def handle(_rec):
        # Upstream hostile body echoing token and fake API key
        return 401, {}, {'error': {'code': f'Bearer {token} sk-abcdef123456', 'message': token}}

    with _LoopbackDecisionServer(handle) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': token,
            },
            cache_path=tmp_path / 'pregate.json',
            log_path=log_file,
            allow_loopback=True,
        )
        verdict = gate.evaluate(_news_item('hn:401', title='Unauthorized test'))

    assert verdict.skip is False
    assert verdict.action == 'fail_open'
    assert verdict.reason == 'http_401'
    assert token not in caplog.text
    assert 'sk-abcdef123456' not in caplog.text
    logged_text = log_file.read_text(encoding='utf-8')
    assert token not in logged_text
    assert 'sk-abcdef123456' not in logged_text
    logged = json.loads(logged_text.strip())
    assert logged['error_code'] is None  # arbitrary upstream error.code rejected by whitelist
    assert logged['http_status'] == 401


# ---------------------------------------------------------------------------
# 5. R1 Blocker Regressions (B1 - B8)
# ---------------------------------------------------------------------------

class _RawTcpServer:
    """Single-connection-loop raw TCP loopback server for short-read / raw status line tests."""

    def __init__(self, responder_fn):
        self._responder_fn = responder_fn
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(('127.0.0.1', 0))
        self.port = self._sock.getsockname()[1]
        self.base_url = f'http://127.0.0.1:{self.port}'
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self._stop = threading.Event()
        self.count = 0
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(1.0)
                try:
                    buf = b''
                    while b'\r\n\r\n' not in buf:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        buf += chunk
                    head, _, rest = buf.partition(b'\r\n\r\n')
                    req_len = 0
                    for line in head.decode('latin-1').splitlines()[1:]:
                        if line.lower().startswith('content-length:'):
                            req_len = int(line.split(':', 1)[1].strip())
                            break
                    while len(rest) < req_len:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        rest += chunk
                except OSError:
                    pass
                self.count += 1
                raw_resp = self._responder_fn(self.count)
                try:
                    conn.sendall(raw_resp)
                    conn.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        self._sock.close()
        self._thread.join(timeout=5)


@pytest.mark.parametrize(
    'bad_usage',
    [
        'OMIT',
        None,
        {},
        {'total_tokens': 100, 'total_output_tokens': 0},
        {'total_tokens': -1, 'total_input_tokens': 0, 'total_output_tokens': 0},
        {'total_tokens': True, 'total_input_tokens': 1, 'total_output_tokens': 0},
        {'total_tokens': 100.5, 'total_input_tokens': 100, 'total_output_tokens': 0},
        {'total_tokens': '100', 'total_input_tokens': 100, 'total_output_tokens': 0},
        {'total_tokens': 1 << 53, 'total_input_tokens': 0, 'total_output_tokens': 0},
    ],
)
def test_b1_malformed_usage_fails_open_and_never_caches(tmp_path, bad_usage):
    body = _decision_response(0.05, 'ad_promo')
    if bad_usage == 'OMIT':
        body.pop('usage')
    else:
        body['usage'] = bad_usage
    cache_file = tmp_path / 'pregate.json'
    with _LoopbackDecisionServer(lambda _rec: (200, {}, body)) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b1-tok',
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        verdict = gate.evaluate(_news_item('mit-news-ai:b1u', title='Bad usage test'))
        gate.save()
    assert verdict.skip is False
    assert verdict.action == 'fail_open'
    assert not cache_file.exists()


@pytest.mark.parametrize('valid_tokens', [0, (1 << 53) - 1])
def test_b1_boundary_valid_usage_values_are_accepted(tmp_path, valid_tokens):
    body = _decision_response(0.05, 'ad_promo')
    body['usage'] = {
        'total_tokens': valid_tokens,
        'total_input_tokens': valid_tokens,
        'total_output_tokens': 0,
    }
    cache_file = tmp_path / 'pregate.json'
    with _LoopbackDecisionServer(lambda _rec: (200, {}, body)) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b1-ok',
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        verdict = gate.evaluate(_news_item('mit-news-ai:b1ok', title='Boundary valid usage'))
        gate.save()
    assert verdict.skip is True
    assert verdict.noise_category == 'ad_promo'
    assert cache_file.is_file()


@pytest.mark.parametrize(
    ('wt_type', 'nc_type'),
    [
        ('choice', 'choice'),
        (None, 'choice'),
        ('noul', 'noul'),
        ('noul', None),
    ],
)
def test_b1_mismatched_answer_types_fail_open_and_never_cache(tmp_path, wt_type, nc_type):
    body = _decision_response(0.05, 'ad_promo')
    if wt_type is None:
        body['answers']['worth_translating'].pop('type')
    else:
        body['answers']['worth_translating']['type'] = wt_type
    if nc_type is None:
        body['answers']['noise_category'].pop('type')
    else:
        body['answers']['noise_category']['type'] = nc_type
    cache_file = tmp_path / 'pregate.json'
    with _LoopbackDecisionServer(lambda _rec: (200, {}, body)) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b1-type',
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        verdict = gate.evaluate(_news_item('mit-news-ai:b1t', title='Wrong answer type'))
        gate.save()
    assert verdict.skip is False
    assert verdict.action == 'fail_open'
    assert not cache_file.exists()


def test_b1_short_read_content_length_mismatch_fails_open_without_caching(tmp_path):
    valid_json = json.dumps(_decision_response(0.05, 'ad_promo')).encode('utf-8')
    declared_len = len(valid_json) + 200  # claim 200 more bytes, then close connection

    def short_resp(_n):
        return (
            f'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
            f'Content-Length: {declared_len}\r\nConnection: close\r\n\r\n'
        ).encode('ascii') + valid_json

    cache_file = tmp_path / 'pregate.json'
    with _RawTcpServer(short_resp) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b1-short',
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        verdict = gate.evaluate(_news_item('mit-news-ai:b1sr', title='Short read item'))
        gate.save()
    assert verdict.skip is False
    assert verdict.action == 'fail_open'
    assert verdict.reason == 'truncated_response'
    assert not cache_file.exists()


def test_b2_huge_int_10_pow_400_and_corrupt_surrogate_cache_do_not_abort_batch(tmp_path):
    # 1) Server returns 10**400 for item 1, then valid substantive response for item 2.
    huge_raw = (
        '{"answers":{"worth_translating":{"type":"noul","noul":' + ('1' + '0' * 400) + '},'
        '"noise_category":{"type":"choice","choice":"ad_promo"}},'
        '"usage":{"total_tokens":300,"total_input_tokens":300,"total_output_tokens":0}}'
    ).encode('utf-8')
    seq = iter([
        (200, {'Content-Type': 'application/json'}, huge_raw),
        (200, {}, _decision_response(0.92, 'substantive')),
    ])
    cache_file = tmp_path / 'pregate.json'
    # Pre-seed cache with old v1 schema + lone surrogate U+D800 key & field.
    cache_file.write_text(
        '{"schema":"rebang.decision-pregate-cache/1","entries":{"bad\\ud800key":{"noul":0.1}}}',
        encoding='utf-8',
    )

    with _LoopbackDecisionServer(lambda _rec: next(seq)) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b2-tok',
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        tr = Translator(engine='cache', cache=Cache(tmp_path / 'tr' / 'cache.json'))
        it1 = _news_item('mit-news-ai:b2a', title='Huge integer response article', url='https://example.org/b2a')
        it2 = _news_item('mit-news-ai:b2b', title='Normal article after huge int', url='https://example.org/b2b')
        ingest_core.apply_translation(
            [it1, it2],
            (tr.translate_detailed, tr.engine, tr.save),
            cache=tmp_path / 'tr',
            pregate=gate,
        )
    pending_srcs = {rec['src'] for rec in tr.cache.pending.values()}
    assert it1['title'] in pending_srcs  # fail-open
    assert it2['title'] in pending_srcs  # batch completed normally
    saved = json.loads(cache_file.read_text(encoding='utf-8'))
    assert saved['schema'] == pg.CACHE_SCHEMA
    assert pg.content_hash_for(it1) not in saved['entries']
    assert pg.content_hash_for(it2) in saved['entries']

    # Also test v2 cache containing a lone surrogate in a row does not crash load or save.
    surrogate_cache = tmp_path / 'surrogate.json'
    valid_hash = pg.content_hash_for(it2)
    surrogate_cache.write_text(
        '{"schema":"rebang.decision-pregate-cache/2","entries":{'
        '"deadbeef\\ud800":{"noul":0.1,"noise_category":"ad_promo","model":"decision-2","template":"v1"},'
        f'"{valid_hash}":{{"noul":0.92,"noise_category":"substantive","model":"decision-2","template":"v1","evaluated_at":"2026-12-25T10:00:00+08:00"}}'
        '}}',
        encoding='utf-8',
    )
    loaded = pg.DecisionPreGateCache(surrogate_cache)
    assert valid_hash in loaded.entries
    assert len(loaded.entries) == 1
    loaded.put(pg.content_hash_for(it1), noul=0.8, noise_category='substantive', is_noise=False)
    loaded.save()
    assert len(json.loads(surrogate_cache.read_text(encoding='utf-8'))['entries']) == 2


def test_b3_exception_chain_bad_status_line_and_truncated_meta_never_leak_secrets(tmp_path, caplog):
    token = 'gw-super-secret-b3-9876543210'
    token_prefix = 'gw-super-'
    log_file = tmp_path / 'b3.jsonl'
    caplog.set_level(logging.INFO, logger='rebang.translate.pregate')

    # 1) 401 reason phrase embedding token
    def resp_401(_n):
        return (
            f'HTTP/1.1 401 Unauthorized Bearer {token}\r\n'
            f'Content-Length: 0\r\nConnection: close\r\n\r\n'
        ).encode('ascii')

    with _RawTcpServer(resp_401) as srv1:
        cfg1 = gw.resolve_decision_gateway_config(
            {'REBANG_AI_GATEWAY_URL': srv1.base_url, 'REBANG_AI_GATEWAY_TOKEN': token},
            allow_loopback=True,
        )
        assert cfg1 is not None
        with pytest.raises(gw.GatewayDecisionError) as exc_401:
            gw.post_gateway_decisions(cfg1, input_text=pg.build_decision_input(_news_item()), questions=pg.DECISION_QUESTIONS)
        tb_text = ''.join(traceback.format_exception(exc_401.type, exc_401.value, exc_401.tb))
        assert exc_401.value.__cause__ is None
        assert exc_401.value.__suppress_context__ is True
        assert exc_401.value.http_status == 401
        for blob in (str(exc_401.value), repr(exc_401.value), tb_text):
            assert token not in blob
            assert token_prefix not in blob

    # 2) BadStatusLine embedding token
    def resp_bad_line(_n):
        return f'GARBAGE_STATUS Bearer {token}\r\n\r\n'.encode('ascii')

    with _RawTcpServer(resp_bad_line) as srv2:
        cfg2 = gw.resolve_decision_gateway_config(
            {'REBANG_AI_GATEWAY_URL': srv2.base_url, 'REBANG_AI_GATEWAY_TOKEN': token},
            allow_loopback=True,
        )
        assert cfg2 is not None
        with pytest.raises(gw.GatewayDecisionError) as exc_bsl:
            gw.post_gateway_decisions(cfg2, input_text=pg.build_decision_input(_news_item()), questions=pg.DECISION_QUESTIONS)
        tb_bsl = ''.join(traceback.format_exception(exc_bsl.type, exc_bsl.value, exc_bsl.tb))
        assert exc_bsl.value.category == 'transport'
        assert exc_bsl.value.reason == 'network'
        for blob in (str(exc_bsl.value), repr(exc_bsl.value), tb_bsl):
            assert token not in blob
            assert token_prefix not in blob

        # Also run through DecisionPreGate with 119-char item_id + token & 55-char source_id + token
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv2.base_url,
                'REBANG_AI_GATEWAY_TOKEN': token,
            },
            cache_path=tmp_path / 'b3_cache.json',
            log_path=log_file,
            allow_loopback=True,
        )
        hostile_item = _news_item(
            item_id=('a' * 119) + token,
            source_id=('b' * 55) + token,
            title='Meta truncation secret test',
        )
        verdict = gate.evaluate(hostile_item)

    assert verdict.skip is False and verdict.action == 'fail_open' and verdict.reason == 'network'
    assert gate.consecutive_errors == 1
    events_json = json.dumps(gate.events, ensure_ascii=False)
    jsonl_text = log_file.read_text(encoding='utf-8')
    for sink in (events_json, caplog.text, jsonl_text):
        assert token not in sink
        assert token_prefix not in sink


def test_b4_symlink_hardlink_predictable_tmp_and_pending_json_are_refused(tmp_path):
    sentinel = tmp_path / 'sentinel.txt'
    sentinel_bytes = b'SENTINEL-IMMUTABLE-CONTENT-12345\n'
    sentinel.write_bytes(sentinel_bytes)

    pending_file = tmp_path / 'pending.json'
    pending_bytes = b'{"schema":"rebang.translate-pending/1","pending":{"k":{"src":"hello","src_lang":"en"}}}\n'
    pending_file.write_bytes(pending_bytes)

    def ok_post(_cfg, *, input_text, questions, timeout):
        return (
            _decision_response(0.10, 'ad_promo')['answers'],
            {'total_tokens': 300, 'total_input_tokens': 300, 'total_output_tokens': 0},
        )

    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/decisions', token='gw-b4', model='decision-2')

    # 1) Cache path is a symlink to sentinel -> read & save refused; sentinel untouched.
    cache_symlink = tmp_path / 'cache-link.json'
    os.symlink(sentinel, cache_symlink)
    gate1 = pg.DecisionPreGate(
        mode='enforce',
        config=cfg,
        cache=pg.DecisionPreGateCache(cache_symlink),
        post_fn=ok_post,
    )
    gate1.evaluate(_news_item('mit-news-ai:b4-1', title='Symlink cache target'))
    gate1.save()
    assert sentinel.read_bytes() == sentinel_bytes
    assert cache_symlink.is_symlink()

    # 2) Log path is a hardlink to sentinel -> append refused; sentinel untouched.
    log_hardlink = tmp_path / 'log-hardlink.jsonl'
    os.link(sentinel, log_hardlink)
    gate2 = pg.DecisionPreGate(
        mode='enforce',
        config=cfg,
        cache=pg.DecisionPreGateCache(None),
        log_path=log_hardlink,
        post_fn=ok_post,
    )
    gate2.evaluate(_news_item('mit-news-ai:b4-2', title='Hardlink log target'))
    assert sentinel.read_bytes() == sentinel_bytes

    # 3) Pre-planted predictable .<name>.<pid>.tmp symlink -> ignored by random exclusive temp file.
    real_cache = tmp_path / 'safe-cache.json'
    predictable_tmp = tmp_path / f'.{real_cache.name}.{os.getpid()}.tmp'
    os.symlink(sentinel, predictable_tmp)
    gate3 = pg.DecisionPreGate(
        mode='enforce',
        config=cfg,
        cache=pg.DecisionPreGateCache(real_cache),
        post_fn=ok_post,
    )
    gate3.evaluate(_news_item('mit-news-ai:b4-3', title='Predictable tmp symlink attack'))
    gate3.save()
    assert sentinel.read_bytes() == sentinel_bytes
    assert real_cache.is_file() and not real_cache.is_symlink()

    # 4) Pointing cache or log directly (or via symlink) to pending.json -> rejected; pending.json untouched.
    with pytest.raises(ValueError, match='forbidden_path'):
        pg.DecisionPreGateCache(pending_file)
    pending_link = tmp_path / 'sneaky-link.json'
    os.symlink(pending_file, pending_link)
    with pytest.raises(ValueError, match='forbidden_path'):
        pg.DecisionPreGateCache(pending_link)
    gate4 = pg.DecisionPreGate.from_env(
        {
            'REBANG_DECISION_PREGATE_MODE': 'enforce',
            'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com',
            'REBANG_AI_GATEWAY_TOKEN': 'gw-b4',
            'REBANG_DECISION_PREGATE_CACHE': str(pending_file),
            'REBANG_DECISION_PREGATE_LOG': str(pending_file),
        },
        post_fn=ok_post,
    )
    gate4.evaluate(_news_item('mit-news-ai:b4-4', title='Pending overlap guard'))
    gate4.save()
    assert pending_file.read_bytes() == pending_bytes


def test_b5_circuit_or_missing_creds_bypasses_cached_noise_and_mixed_errors_reset(tmp_path, monkeypatch):
    cache_file = tmp_path / 'b5-pregate.json'
    cached_noise_item = _news_item(
        'mit-news-ai:b5-cached',
        title='Previously cached ad promo',
        url='https://example.org/b5-cached',
    )
    # Pre-seed noise decision in v2 cache
    seed_cache = pg.DecisionPreGateCache(cache_file)
    seed_cache.put(
        pg.content_hash_for(cached_noise_item),
        noul=0.05,
        noise_category='ad_promo',
        is_noise=True,
    )
    seed_cache.save()

    # 1) Missing credentials -> MUST fail-open even for pre-cached noise (0 requests, not skipped).
    gate_no_creds = pg.DecisionPreGate.from_env(
        {'REBANG_DECISION_PREGATE_MODE': 'enforce'},
        cache_path=cache_file,
    )
    v_nc = gate_no_creds.evaluate(cached_noise_item)
    assert v_nc.skip is False and v_nc.action == 'fail_open' and v_nc.reason == 'missing_credentials'

    # 2) After 429 trips circuit -> cached noise item MUST fail-open (0 extra requests, not skipped).
    with _LoopbackDecisionServer(lambda _rec: (429, {}, {'error': {'code': 'GATEWAY_BUDGET_EXCEEDED'}})) as srv429:
        gate_429 = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv429.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b5-429',
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        v_cold = gate_429.evaluate(_news_item('mit-news-ai:b5-cold', title='Cold trigger', url='https://example.org/b5-cold'))
        v_hot = gate_429.evaluate(cached_noise_item)
    assert v_cold.circuit_tripped is True and v_cold.skip is False
    assert v_hot.skip is False and v_hot.action == 'circuit_open'
    assert len(srv429.requests) == 1

    # 3) After 3 consecutive 500s -> cached noise item MUST fail-open.
    with _LoopbackDecisionServer(lambda _rec: (500, {}, b'err')) as srv500:
        gate_500 = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv500.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b5-500',
            },
            cache_path=cache_file,
            allow_loopback=True,
        )
        for i in range(3):
            gate_500.evaluate(_news_item(f'mit-news-ai:b5-e{i}', title=f'Err {i}', url=f'https://example.org/e{i}'))
        v_hot_500 = gate_500.evaluate(cached_noise_item)
    assert v_hot_500.skip is False and v_hot_500.action == 'circuit_open'
    assert len(srv500.requests) == 3

    # 4) Mixed sequence 502 -> 401 -> 503 -> 500 -> 200 MUST NOT falsely trip circuit.
    seq = iter([
        (502, {}, b'bad gw'),
        (401, {}, b'unauth'),
        (503, {}, b'unavail'),
        (500, {}, b'err'),
        (200, {}, _decision_response(0.08, 'ad_promo')),
    ])
    with _LoopbackDecisionServer(lambda _rec: next(seq)) as srv_mix:
        gate_mix = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv_mix.base_url,
                'REBANG_AI_GATEWAY_TOKEN': 'gw-b5-mix',
            },
            cache_path=tmp_path / 'mix-cache.json',
            allow_loopback=True,
        )
        res = [
            gate_mix.evaluate(_news_item(f'mit-news-ai:m{i}', title=f'Mix {i}', url=f'https://example.org/m{i}'))
            for i in range(5)
        ]
    assert len(srv_mix.requests) == 5
    assert all(r.circuit_tripped is False for r in res)
    assert res[4].skip is True and res[4].noise_category == 'ad_promo'

    # 5) Batch-level shared pregate via blogger_common.apply_translation preserves circuit state across items,
    #    while a new Translator instance starts fresh (no cross-batch pollution).
    with _LoopbackDecisionServer(lambda _rec: (429, {}, {'error': {'code': 'RATE_LIMIT_EXCEEDED'}})) as srv_batch:
        monkeypatch.setenv('REBANG_DECISION_PREGATE_MODE', 'enforce')
        monkeypatch.setenv('REBANG_AI_GATEWAY_URL', srv_batch.base_url)
        monkeypatch.setenv('REBANG_AI_GATEWAY_TOKEN', 'gw-b5-batch')
        # Allow loopback via pregate_for_translator wrapper for this offline test.
        orig_from_env = pg.DecisionPreGate.from_env
        monkeypatch.setattr(
            pg.DecisionPreGate,
            'from_env',
            classmethod(lambda cls, env=None, **kw: orig_from_env(env, **{**kw, 'allow_loopback': True})),
        )
        tr_batch1 = Translator(engine='cache', cache=Cache(tmp_path / 'b1' / 'cache.json'))
        p1 = _blogger_item('x-karpathy:b5-1', title='Batch item 1', url='https://x.com/k/1')
        p2 = _blogger_item('x-karpathy:b5-2', title='Batch item 2', url='https://x.com/k/2')
        blogger_common.apply_translation(p1, tr_batch1)
        blogger_common.apply_translation(p2, tr_batch1)
        assert len(srv_batch.requests) == 1  # shared circuit stopped item 2!

        tr_batch2 = Translator(engine='cache', cache=Cache(tmp_path / 'b2' / 'cache.json'))
        p3 = _blogger_item('x-karpathy:b5-3', title='Fresh batch item 3', url='https://x.com/k/3')
        blogger_common.apply_translation(p3, tr_batch2)
        assert len(srv_batch.requests) == 2  # fresh Translator got fresh circuit!


def test_b6_original_zh_mixed_items_and_translator_none_make_zero_gateway_calls(tmp_path):
    calls = []

    def fail_if_called(cfg, *, input_text, questions, timeout):
        calls.append(input_text)
        return (
            _decision_response(0.05, 'ad_promo')['answers'],
            {'total_tokens': 300, 'total_input_tokens': 300, 'total_output_tokens': 0},
        )

    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/decisions', token='gw-b6', model='decision-2')
    gate = pg.DecisionPreGate(
        mode='enforce',
        config=cfg,
        cache=pg.DecisionPreGateCache(tmp_path / 'b6.json'),
        post_fn=fail_if_called,
    )

    # 1) subscriptions.translate_preview: lang='zh-CN' with Chinese title + English summary under low_priority
    tr_cache = Translator(engine='cache', cache=Cache(tmp_path / 'sub' / 'cache.json'))
    mixed_zh_sub = _blogger_item(
        'blog-demo:b6-1',
        platform='blog',
        handle='demo',
        lang='zh-CN',
        title='中文标题：深入理解分布式存储系统',
        summary='Detailed English abstract explaining Raft consensus and compaction benchmarks.',
        body='',
        url='https://demo.example/zh-mixed',
    )
    out_sub = blogger_subs.translate_preview(
        mixed_zh_sub, 'low_priority', translator=tr_cache, cache=tr_cache.cache, pregate=gate,
    )
    assert calls == []
    assert 'translation_skipped_reason' not in out_sub
    assert any(rec['src'] == mixed_zh_sub['summary'] for rec in tr_cache.cache.pending.values())

    # 2) ingest_core.apply_translation: lang='zh-CN' with Chinese title + English summary
    tr_ing = Translator(engine='cache', cache=Cache(tmp_path / 'ing' / 'cache.json'))
    mixed_zh_news = _news_item(
        'mit-news-ai:b6-2',
        lang='zh-CN',
        title='中文标题：新一代开源大模型发布',
        summary='Full English summary describing model weights, benchmarks, and inference throughput.',
        url='https://example.org/zh-mixed-news',
    )
    ingest_core.apply_translation(
        [mixed_zh_news],
        (tr_ing.translate_detailed, tr_ing.engine, tr_ing.save),
        cache=tmp_path / 'ing',
        pregate=gate,
    )
    assert calls == []
    assert 'translation_skipped_reason' not in mixed_zh_news

    # 3) Translator(engine='none') across all entry points -> 0 requests and no skip tag
    tr_none = Translator(engine='none')
    en_news = _news_item('mit-news-ai:b6-3', title='Sponsor: Buy now', url='https://example.org/none-news')
    ingest_core.apply_translation(
        [en_news],
        (tr_none.translate_detailed, tr_none.engine, tr_none.save),
        cache=tmp_path / 'none',
        pregate=gate,
    )
    en_post = _blogger_item('x-karpathy:b6-4', title='Sponsor: Buy now', url='https://x.com/k/none')
    blogger_common.apply_translation(en_post, tr_none, pregate=gate)
    en_prev = _blogger_item(
        'blog-demo:b6-5',
        platform='blog',
        handle='demo',
        title='Sponsor: Buy now',
        summary='Buy widgets today',
        body='',
        url='https://demo.example/none',
    )
    out_prev = blogger_subs.translate_preview(en_prev, 'low_priority', translator=tr_none, pregate=gate)
    assert calls == []
    assert 'translation_skipped_reason' not in en_news
    assert 'translation_skipped_reason' not in en_post
    assert 'translation_skipped_reason' not in out_prev


@pytest.mark.parametrize('rollback_mode', ['off', 'shadow'])
def test_b7_rollback_clears_stale_skip_markers_and_restores_queues(tmp_path, monkeypatch, rollback_mode):
    def noise_post(cfg, *, input_text, questions, timeout):
        return (
            _decision_response(0.05, 'chatter_spam')['answers'],
            {'total_tokens': 300, 'total_input_tokens': 300, 'total_output_tokens': 0},
        )

    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/decisions', token='gw-b7', model='decision-2')

    # Part A: bloggers.run enforce -> platform failure fallback to previous under off/shadow
    noise_item = _blogger_item(
        'x-karpathy:b7-1',
        title='gm everyone lol',
        summary='gm everyone lol',
        body='gm everyone lol',
        url='https://x.com/karpathy/status/b7-1',
    )
    noise_item['blogger']['quote'] = {'handle': 'someone', 'text': 'Quoted English insight that must queue after rollback'}

    monkeypatch.setattr(
        blogger_run,
        'load_bloggers',
        lambda: {'platforms': [{'id': 'x', 'name': 'X', 'accounts': [{'handle': 'karpathy', 'name': 'Karpathy'}]}]},
    )
    monkeypatch.setattr(
        blogger_run,
        '_platform_x',
        lambda platform, http, fetched_at, opts, sleep, now: (
            [{'handle': 'karpathy', 'name': 'Karpathy', 'status': 'ok', 'count': 1}],
            [{**noise_item, 'blogger': dict(noise_item['blogger']), 'fetched_at': fetched_at}],
        ),
    )

    tr1 = Translator(engine='cache', cache=Cache(tmp_path / 'run1' / 'cache.json'))
    opts1 = blogger_run.Options(translator=tr1, pause=0)
    opts1.pregate = pg.DecisionPreGate(
        mode='enforce', config=cfg, cache=pg.DecisionPreGateCache(tmp_path / 'b7.json'), post_fn=noise_post,
    )
    env1 = blogger_run.run(platform_ids=('x',), http=lambda _u: b'', opts=opts1, sleep=lambda _s: None)
    assert env1['items'][0]['translation_skipped_reason'] == 'chatter_spam'
    assert len(tr1.cache.pending) == 0

    # Run 2: platform fails -> falls back to previous (non-fresh), mode rolled back to off/shadow
    monkeypatch.setattr(
        blogger_run,
        '_platform_x',
        lambda platform, http, fetched_at, opts, sleep, now: (
            [{'handle': 'karpathy', 'name': 'Karpathy', 'status': 'error', 'count': 0, 'error': 'x_dump_stale'}],
            [],
        ),
    )
    tr2 = Translator(engine='cache', cache=Cache(tmp_path / 'run2' / 'cache.json'))
    opts2 = blogger_run.Options(translator=tr2, pause=0)
    opts2.pregate = pg.DecisionPreGate(
        mode=rollback_mode, config=cfg, cache=pg.DecisionPreGateCache(tmp_path / 'b7.json'), post_fn=noise_post,
    )
    env2 = blogger_run.run(platform_ids=('x',), http=lambda _u: b'', previous=env1, opts=opts2, sleep=lambda _s: None)
    assert 'translation_skipped_reason' not in env2['items'][0]
    pending_srcs = {rec['src'] for rec in tr2.cache.pending.values()}
    assert noise_item['blogger']['quote']['text'] in pending_srcs

    # Part B: reused news item dict in ingest_core.apply_translation after enforce -> switch to off/shadow
    reused_news = _news_item('mit-news-ai:b7-2', title='Sponsor: Buy now', url='https://example.org/b7-2')
    tr_n1 = Translator(engine='cache', cache=Cache(tmp_path / 'n1' / 'cache.json'))
    ingest_core.apply_translation(
        [reused_news],
        (tr_n1.translate_detailed, tr_n1.engine, tr_n1.save),
        cache=tmp_path / 'n1',
        pregate=pg.DecisionPreGate(
            mode='enforce', config=cfg, cache=pg.DecisionPreGateCache(tmp_path / 'b7n.json'), post_fn=noise_post,
        ),
    )
    assert reused_news['translation_skipped_reason'] == 'chatter_spam'
    assert len(tr_n1.cache.pending) == 0

    tr_n2 = Translator(engine='cache', cache=Cache(tmp_path / 'n2' / 'cache.json'))
    ingest_core.apply_translation(
        [reused_news],
        (tr_n2.translate_detailed, tr_n2.engine, tr_n2.save),
        cache=tmp_path / 'n2',
        pregate=pg.DecisionPreGate(
            mode=rollback_mode, config=cfg, cache=pg.DecisionPreGateCache(tmp_path / 'b7n.json'), post_fn=noise_post,
        ),
    )
    assert 'translation_skipped_reason' not in reused_news
    n2_srcs = {rec['src'] for rec in tr_n2.cache.pending.values()}
    assert reused_news['title'] in n2_srcs
    assert reused_news['summary'] in n2_srcs


def test_b8_float_precision_url_dedupe_and_singleflight_concurrency(tmp_path):
    cache_file = tmp_path / 'b8.json'
    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/decisions', token='gw-b8', model='decision-2')

    # 1) Exact float precision 0.3499999 persists without rounding flip to 0.35
    def borderline_post(_cfg, *, input_text, questions, timeout):
        return (
            _decision_response(0.3499999, 'ad_promo')['answers'],
            {'total_tokens': 300, 'total_input_tokens': 300, 'total_output_tokens': 0},
        )

    item_a = _news_item('mit-news-ai:tmp-id-1', title='Borderline promo', url='https://example.org/promo/#frag')
    item_b = _news_item('mit-news-ai:tmp-id-2', title='Borderline promo', url='https://EXAMPLE.ORG/promo')

    gate1 = pg.DecisionPreGate(
        mode='enforce', config=cfg, cache=pg.DecisionPreGateCache(cache_file), post_fn=borderline_post,
    )
    v1 = gate1.evaluate(item_a)
    gate1.save()
    assert v1.skip is True and v1.noul == pytest.approx(0.3499999, rel=0, abs=1e-12)

    # 2) Reloaded cache preserves 0.3499999 AND same canonical URL/content with different temporary id hits cache!
    calls_reload = []

    def fail_reload(*_args, **_kwargs):
        calls_reload.append(1)
        raise AssertionError('should have hit dedupe cache')

    gate2 = pg.DecisionPreGate(
        mode='enforce', config=cfg, cache=pg.DecisionPreGateCache(cache_file), post_fn=fail_reload,
    )
    v2 = gate2.evaluate(item_b)
    assert v2.skip is True
    assert v2.cache_hit is True
    assert v2.noul == pytest.approx(0.3499999, rel=0, abs=1e-12)
    assert calls_reload == []

    # 3) 8 concurrent threads for the SAME article -> strictly 1 upstream request!
    same_calls = []
    same_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def slow_same_post(_cfg, *, input_text, questions, timeout):
        with same_lock:
            same_calls.append(input_text)
        entered.set()
        release.wait(timeout=2.0)
        return (
            _decision_response(0.11, 'ad_promo')['answers'],
            {'total_tokens': 310, 'total_input_tokens': 310, 'total_output_tokens': 0},
        )

    gate_sf = pg.DecisionPreGate(
        mode='enforce', config=cfg, cache=pg.DecisionPreGateCache(None), post_fn=slow_same_post,
    )
    same_item = _news_item('mit-news-ai:sf1', title='Concurrent identical article', url='https://example.org/sf1')

    def _release_soon():
        entered.wait(timeout=2.0)
        threading.Event().wait(0.05)
        release.set()

    releaser = threading.Thread(target=_release_soon, daemon=True)
    releaser.start()
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(gate_sf.evaluate, same_item) for _ in range(8)]
        verdicts = [f.result(timeout=5.0) for f in futs]
    releaser.join(timeout=2.0)
    assert len(same_calls) == 1
    assert all(v.skip is True and v.noise_category == 'ad_promo' for v in verdicts)
    assert sum(1 for v in verdicts if v.cache_hit) == 7

    # 4) Distinct articles run concurrently without blocking each other (2-party barrier inside post_fn).
    barrier = threading.Barrier(2, timeout=2.0)

    def parallel_distinct_post(_cfg, *, input_text, questions, timeout):
        barrier.wait()  # Would deadlock/timeout if distinct keys were serialized!
        return (
            _decision_response(0.95, 'substantive')['answers'],
            {'total_tokens': 320, 'total_input_tokens': 320, 'total_output_tokens': 0},
        )

    gate_par = pg.DecisionPreGate(
        mode='enforce', config=cfg, cache=pg.DecisionPreGateCache(None), post_fn=parallel_distinct_post,
    )
    d1 = _news_item('mit-news-ai:par1', title='Distinct article one', url='https://example.org/par1')
    d2 = _news_item('mit-news-ai:par2', title='Distinct article two', url='https://example.org/par2')
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(gate_par.evaluate, d1)
        f2 = pool.submit(gate_par.evaluate, d2)
        r1, r2 = f1.result(timeout=5.0), f2.result(timeout=5.0)
    assert r1.skip is False and r2.skip is False
    assert gate_par.stats['gateway_calls'] == 2


def test_b3_bearer_in_long_id_and_source_id_under_401_does_not_abort_batch(tmp_path, caplog):
    token = 'gw-bearer-b3-r2-secret-778899'
    token_prefix = 'gw-bearer-b3'
    log_file = tmp_path / 'b3-r2.jsonl'
    caplog.set_level(logging.INFO, logger='rebang.translate.pregate')

    def resp_401(_n):
        return (
            f'HTTP/1.1 401 Unauthorized Bearer {token}\r\n'
            f'Content-Length: 0\r\nConnection: close\r\n\r\n'
        ).encode('ascii')

    with _RawTcpServer(resp_401) as srv:
        gate = pg.DecisionPreGate.from_env(
            {
                'REBANG_DECISION_PREGATE_MODE': 'enforce',
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': token,
            },
            cache_path=tmp_path / 'b3-r2-cache.json',
            log_path=log_file,
            allow_loopback=True,
        )
        tr = Translator(engine='cache', cache=Cache(tmp_path / 'tr' / 'cache.json'))
        hostile_item = _news_item(
            item_id=('x' * 110) + ' Bearer ' + token,
            source_id=('x' * 45) + ' Bearer ' + token,
            title='First hostile bearer metadata article',
            url='https://example.org/b3-hostile',
        )
        normal_item = _news_item(
            item_id='mit-news-ai:b3-normal-2',
            title='Second normal article in same batch',
            url='https://example.org/b3-normal',
        )
        # Must NOT raise JSONDecodeError or abort the batch.
        ingest_core.apply_translation(
            [hostile_item, normal_item],
            (tr.translate_detailed, tr.engine, tr.save),
            cache=tmp_path / 'tr',
            pregate=gate,
        )

    pending_srcs = {rec['src'] for rec in tr.cache.pending.values()}
    assert hostile_item['title'] in pending_srcs
    assert normal_item['title'] in pending_srcs
    assert len(gate.events) == 2

    jsonl_lines = [ln for ln in log_file.read_text(encoding='utf-8').splitlines() if ln.strip()]
    assert len(jsonl_lines) == 2
    parsed_lines = [json.loads(ln) for ln in jsonl_lines]
    assert parsed_lines[0]['http_status'] == 401
    assert parsed_lines[1]['http_status'] == 401

    events_json = json.dumps(gate.events, ensure_ascii=False)
    for sink in (events_json, caplog.text, '\n'.join(jsonl_lines)):
        assert token not in sink
        assert token_prefix not in sink


def test_b4_case_alias_pending_json_direct_init_and_self_loop_symlink(tmp_path):
    pending_file = tmp_path / 'pending.json'
    pending_bytes = b'{"schema":"rebang.translate-pending/1","pending":{"k":{"src":"keep","src_lang":"en"}}}\n'
    pending_file.write_bytes(pending_bytes)
    pending_upper = tmp_path / 'PENDING.JSON'

    def ok_post(_cfg, *, input_text, questions, timeout):
        return (
            _decision_response(0.10, 'ad_promo')['answers'],
            {'total_tokens': 300, 'total_input_tokens': 300, 'total_output_tokens': 0},
        )

    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/decisions', token='gw-b4-r2', model='decision-2')

    # 1) Case-insensitive PENDING.JSON alias rejected for both cache and log (direct & from_env).
    with pytest.raises(ValueError, match='forbidden_path'):
        pg.DecisionPreGateCache(pending_upper)

    gate_env_upper = pg.DecisionPreGate.from_env(
        {
            'REBANG_DECISION_PREGATE_MODE': 'enforce',
            'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com',
            'REBANG_AI_GATEWAY_TOKEN': 'gw-b4-r2',
            'REBANG_DECISION_PREGATE_CACHE': str(pending_upper),
            'REBANG_DECISION_PREGATE_LOG': str(pending_upper),
        },
        post_fn=ok_post,
    )
    assert gate_env_upper.cache.path is None
    assert gate_env_upper.log_path is None
    v_upper = gate_env_upper.evaluate(_news_item('mit-news-ai:b4-u', title='Case alias test', url='https://example.org/b4u'))
    gate_env_upper.save()
    assert v_upper.skip is True
    assert pending_file.read_bytes() == pending_bytes

    # 2) Direct DecisionPreGate(log_path=pending.json / PENDING.JSON) must also refuse & preserve bytes.
    for target_log in (pending_file, pending_upper):
        gate_direct = pg.DecisionPreGate(
            mode='enforce',
            config=cfg,
            cache=pg.DecisionPreGateCache(None),
            log_path=target_log,
            post_fn=ok_post,
        )
        assert gate_direct.log_path is None
        gate_direct.evaluate(_news_item('mit-news-ai:b4-d', title='Direct init log test', url='https://example.org/b4d'))
    assert pending_file.read_bytes() == pending_bytes

    # 3) Self-referential symlink loop must NOT raise RuntimeError; degrades safely with 0 writes.
    self_loop = tmp_path / 'self-loop.json'
    os.symlink(self_loop, self_loop)

    loop_cache = pg.DecisionPreGateCache(self_loop)
    assert loop_cache.path is None

    gate_loop_env = pg.DecisionPreGate.from_env(
        {
            'REBANG_DECISION_PREGATE_MODE': 'enforce',
            'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com',
            'REBANG_AI_GATEWAY_TOKEN': 'gw-b4-r2',
            'REBANG_DECISION_PREGATE_CACHE': str(self_loop),
            'REBANG_DECISION_PREGATE_LOG': str(self_loop),
        },
        post_fn=ok_post,
    )
    assert gate_loop_env.cache.path is None
    assert gate_loop_env.log_path is None
    v_loop = gate_loop_env.evaluate(_news_item('mit-news-ai:b4-l', title='Self loop test', url='https://example.org/b4l'))
    gate_loop_env.save()
    assert v_loop.skip is True

    gate_loop_direct = pg.DecisionPreGate(
        mode='enforce',
        config=cfg,
        cache=loop_cache,
        log_path=self_loop,
        post_fn=ok_post,
    )
    assert gate_loop_direct.log_path is None
    assert self_loop.is_symlink()


def test_b8_cross_instance_same_path_singleflight_and_eight_way_distinct_parallelism(tmp_path):
    shared_cache = tmp_path / 'shared-8-instances.json'
    cfg = gw.GatewayConfig(url='https://ai-gw.kwinweng.com/v1/decisions', token='gw-b8-r2', model='decision-2')

    upstream_calls: list[str] = []
    calls_lock = threading.Lock()

    def counted_post(_cfg, *, input_text, questions, timeout):
        with calls_lock:
            upstream_calls.append(input_text)
        # Small pause ensures waiters overlap in-flight while never blocking distinct keys.
        threading.Event().wait(0.03)
        return (
            _decision_response(0.11, 'ad_promo')['answers'],
            {'total_tokens': 310, 'total_input_tokens': 310, 'total_output_tokens': 0},
        )

    # Pre-construct 8 independent DecisionPreGate instances pointing to the SAME empty cache path.
    gates = [
        pg.DecisionPreGate(
            mode='enforce',
            config=cfg,
            cache=pg.DecisionPreGateCache(shared_cache),
            post_fn=counted_post,
        )
        for _ in range(8)
    ]

    # Round 1 & Round 2: 8 threads simultaneously evaluate the same article (different temp IDs).
    for round_idx in (1, 2):
        start_barrier = threading.Barrier(8, timeout=5.0)
        url = f'https://example.org/shared-round-{round_idx}'
        title = f'Shared concurrent promo round {round_idx}'

        def _worker(
            idx: int,
            *,
            r_idx: int = round_idx,
            r_title: str = title,
            r_url: str = url,
            barrier: threading.Barrier = start_barrier,
        ):
            item = _news_item(f'mit-news-ai:r{r_idx}-tmp-{idx}', title=r_title, url=r_url)
            barrier.wait()
            return gates[idx].evaluate(item)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_worker, i) for i in range(8)]
            verdicts = [f.result(timeout=5.0) for f in futs]

        assert len(upstream_calls) == round_idx
        assert all(v.skip is True and v.noise_category == 'ad_promo' for v in verdicts)
        assert sum(1 for v in verdicts if v.cache_hit) == 7
        assert sum(1 for v in verdicts if not v.cache_hit) == 1

    # 8 distinct articles across 8 independent instances on the SAME cache path: peak concurrency == 8.
    active = 0
    peak = 0
    peak_lock = threading.Lock()
    distinct_barrier = threading.Barrier(8, timeout=5.0)

    def eight_way_post(_cfg, *, input_text, questions, timeout):
        nonlocal active, peak
        with peak_lock:
            active += 1
            peak = max(peak, active)
        try:
            distinct_barrier.wait()  # Proves all 8 distinct keys run in parallel simultaneously!
            return (
                _decision_response(0.95, 'substantive')['answers'],
                {'total_tokens': 320, 'total_input_tokens': 320, 'total_output_tokens': 0},
            )
        finally:
            with peak_lock:
                active -= 1

    distinct_gates = [
        pg.DecisionPreGate(
            mode='enforce',
            config=cfg,
            cache=pg.DecisionPreGateCache(shared_cache),
            post_fn=eight_way_post,
        )
        for _ in range(8)
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [
            pool.submit(
                distinct_gates[i].evaluate,
                _news_item(f'mit-news-ai:dist-{i}', title=f'Distinct concurrent article {i}', url=f'https://example.org/dist-{i}'),
            )
            for i in range(8)
        ]
        distinct_verdicts = [f.result(timeout=5.0) for f in futs]

    assert peak == 8
    assert all(v.skip is False and v.cache_hit is False for v in distinct_verdicts)
