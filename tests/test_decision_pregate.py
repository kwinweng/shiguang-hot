"""Offline unit, integration, and loopback E2E tests for Step 3 decision-2 pre-gate (item:968)."""
from __future__ import annotations

import json
import logging
import socket
import threading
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


def test_sanitize_usage_supports_decision_int_fields_and_strips_arbitrary_values():
    raw = {
        'total_tokens': 567,
        'total_input_tokens': 567,
        'total_output_tokens': 0,
        'input_tokens_by_modality': [{'modality': 'text', 'tokens': 567}],
        'secret_echo': 'Bearer leaked-token',
        'prompt_tokens': True,
        'completion_tokens': -5,
    }
    assert gw.sanitize_usage(raw) == {
        'total_tokens': 567,
        'total_input_tokens': 567,
        'total_output_tokens': 0,
    }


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

    # Response size limit (> MAX_RESPONSE_BYTES) must raise ValueError.
    monkeypatch.setattr(gw, 'MAX_RESPONSE_BYTES', 64)
    with _LoopbackDecisionServer(lambda _rec: (200, {}, _decision_response(0.91, 'substantive'))) as srv2:
        cfg2 = gw.resolve_decision_gateway_config(
            {'REBANG_AI_GATEWAY_URL': srv2.base_url, 'REBANG_AI_GATEWAY_TOKEN': token},
            allow_loopback=True,
        )
        assert cfg2 is not None
        with pytest.raises(ValueError, match='response_too_large'):
            gw.post_gateway_decisions(
                cfg2,
                input_text=pg.build_decision_input(_news_item()),
                questions=pg.DECISION_QUESTIONS,
            )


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
    with pytest.raises(ValueError, match='forbidden_db_cache_path'):
        pg.DecisionPreGateCache(tmp_path / 'tg.db')
    with pytest.raises(ValueError, match='forbidden_db_cache_path'):
        pg.DecisionPreGateCache(tmp_path / 'requests.sqlite3')

    cache_file = tmp_path / 'decision-pregate-cache.json'
    calls = []

    def fake_post(cfg, *, input_text, questions, timeout):
        calls.append(input_text)
        return _decision_response(0.08, 'ad_promo')['answers'], {'total_tokens': 340}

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
        title_line = [ln for ln in rec['body']['input'].splitlines() if ln.startswith('Title:')][0]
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
        return _decision_response(0.05, 'chatter_spam')['answers'], {'total_tokens': 330}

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
