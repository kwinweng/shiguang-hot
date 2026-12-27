"""End-to-end offline tests for CLI fast-path, `_worker.py`, `generate.py`, private isolation, and `write_learn_map_site_data()`."""
from __future__ import annotations

from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
import pytest

from rebang.learn_map.generate import (
    PrivateIsolationError,
    check_operating_window,
    run_learn_map,
    save_private_suggestions,
    write_learn_map_site_data,
)
from rebang.learn_map.ledger import LEDGER_FILENAME, load_ledger
from rebang.learn_map.schema import (
    MODEL,
    REASONING_EFFORT,
    SITE_DATA_SCHEMA,
    TRIAL_END_ISO,
    TRIAL_ID,
    contains_forbidden_output_keys,
    make_provenance,
)
from rebang.longform_points.verify import compute_content_hash

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = Path(__file__).resolve().parent / 'fixtures' / 'learn_map_regression.json'


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace('Z', '+00:00'))


def _write_enabled(arch: Path, content: str = TRIAL_ID) -> Path:
    arch.mkdir(parents=True, exist_ok=True)
    p = arch / 'ENABLED'
    p.write_text(content + '\n', encoding='utf-8')
    return p


def _build_synthetic_site(
    site_dir: Path,
    *,
    cards: list[dict],
    pub_id: str = 'pub-abc123',
    blogger_rev: str = 'blog-rev-1',
    today: str = '2026-12-28',
    fixture_flag: bool = False,
    put_second_in_merged: bool = True,
) -> dict[str, dict]:
    """Create a realistic offline `site-v11/data/` tree including channel pages and `merged.json`."""
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / 'channel' / 'tools').mkdir(parents=True, exist_ok=True)
    (site_dir / 'channel' / 'tech-ai').mkdir(parents=True, exist_ok=True)

    items_by_id: dict[str, dict] = {}
    tools_items: list[dict] = []
    merged_items: list[dict] = []
    id_index: dict[str, str] = {}

    for idx, card in enumerate(cards):
        # Pad paragraph count with benign filler so article_char_count >= 800
        blocks = list(card['blocks'])
        total_len = sum(len(b['text']) for b in blocks)
        if total_len < 900:
            blocks.append({'type': 'p', 'text': '补充说明：本文档详细记录了工程实现背景与架构设计细节，用于辅助研发团队理解系统边界。' * 12})
        item = {
            'id': card['item_id'],
            'kind': 'news',
            'channel': 'tools',
            'source_id': 'openai-blog',
            'source_name': card['source_name'],
            'title': card['title'],
            'published_at': f'{card["published_at"]}T09:00:00+08:00',
            'url': card['article_url'],
            'blocks': blocks,
        }
        items_by_id[item['id']] = item
        if put_second_in_merged and idx == 1:
            merged_items.append(item)
            id_index[item['id']] = 'channel/tools/merged.json'
        else:
            tools_items.append(item)
            id_index[item['id']] = 'channel/tools/page-1.json'

    meta = {
        'schema': 'rebang.site-meta/1',
        'publication_id': pub_id,
        'blogger_revision': blogger_rev,
        'built_at': f'{today}T08:05:00+08:00',
        'today': today,
        'fixture': fixture_flag,
        'channels': [{'slug': 'tools', 'name': '工具与项目', 'order': 5, 'banner': []}],
    }
    (site_dir / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
    (site_dir / 'id-index.json').write_text(json.dumps(id_index, ensure_ascii=False), encoding='utf-8')
    (site_dir / 'channel' / 'tools' / 'page-1.json').write_text(
        json.dumps({'schema': 'rebang.page/1', 'channel': 'tools', 'publication_id': pub_id, 'items': tools_items}, ensure_ascii=False),
        encoding='utf-8',
    )
    if merged_items:
        (site_dir / 'channel' / 'tools' / 'merged.json').write_text(
            json.dumps({'schema': 'rebang.merged/1', 'channel': 'tools', 'publication_id': pub_id, 'items': merged_items}, ensure_ascii=False),
            encoding='utf-8',
        )
    return items_by_id


# ---------- CLI Fast-Path (0 dirs, 0 files, 0 requests, reject naive --now) ----------

def test_cli_fast_path_disabled_expired_and_naive_now(tmp_path):
    base = tmp_path.resolve()
    arch = base / 'never-created-archive'
    priv = base / 'never-created-private'
    log_path = base / 'never-created-logs' / 'learn-map.jsonl'

    # 1. Missing ENABLED -> exit 0, status=skipped, ZERO dirs/files created (both -B -m and -I -B script)
    p1 = subprocess.run(
        [
            sys.executable, '-B', '-m', 'rebang.learn_map',
            '--archive-dir', str(arch),
            '--private-dir', str(priv),
            '--log', str(log_path),
            '--now', '2026-12-28T10:40:00+08:00',
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1.returncode == 0
    out1 = json.loads(p1.stdout)
    assert out1['status'] == 'skipped' and out1['reason'] == 'disabled' and out1['requests_made'] == 0
    assert not arch.exists() and not priv.exists() and not log_path.parent.exists()

    p1_iso = subprocess.run(
        [
            sys.executable, '-I', '-B', str(ROOT / 'rebang' / 'learn_map' / '__main__.py'),
            '--archive-dir', str(arch),
            '--private-dir', str(priv),
            '--log', str(log_path),
            '--now', '2026-12-28T10:40:00+08:00',
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1_iso.returncode == 0
    assert json.loads(p1_iso.stdout)['status'] == 'skipped'
    assert not arch.exists() and not priv.exists() and not log_path.parent.exists()

    # 2. Expired (--now >= 2027-01-11T00:00:00+08:00) EVEN WITH ENABLED -> exit 0, skipped, 0 writes
    _write_enabled(arch)
    p2 = subprocess.run(
        [
            sys.executable, '-B', '-m', 'rebang.learn_map',
            '--archive-dir', str(arch),
            '--private-dir', str(priv),
            '--log', str(log_path),
            '--now', '2027-01-11T00:00:00+08:00',
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p2.returncode == 0
    out2 = json.loads(p2.stdout)
    assert out2['status'] == 'skipped' and out2['reason'] == 'trial_expired'
    assert not (arch / LEDGER_FILENAME).exists() and not log_path.exists()

    # 3. Naive --now (missing timezone) -> MUST exit non-zero!
    p3 = subprocess.run(
        [
            sys.executable, '-B', '-m', 'rebang.learn_map',
            '--archive-dir', str(arch),
            '--now', '2026-12-28T10:40:00',
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p3.returncode != 0
    assert 'timezone' in p3.stderr.lower()

    # 4. --now without --allow-test-clock when enabled & within window -> exit non-zero!
    p4 = subprocess.run(
        [
            sys.executable, '-B', '-m', 'rebang.learn_map',
            '--archive-dir', str(arch),
            '--now', '2026-12-28T10:40:00+08:00',
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p4.returncode != 0
    assert 'allow-test-clock' in p4.stderr


# ---------- Operating Window (:36-:47 & >= 40s remaining) ----------

def test_operating_window_boundaries():
    assert check_operating_window(_dt('2026-12-28T10:35:59+08:00'))[:2] == (False, 'outside_operating_window')
    assert check_operating_window(_dt('2026-12-28T10:36:00+08:00'))[:2] == (True, None)
    assert check_operating_window(_dt('2026-12-28T10:47:20+08:00'))[:2] == (True, None)
    assert check_operating_window(_dt('2026-12-28T10:47:21+08:00'))[:2] == (False, 'insufficient_window_remaining')
    assert check_operating_window(_dt('2026-12-28T10:48:00+08:00'))[:2] == (False, 'outside_operating_window')
    assert check_operating_window(_dt('2027-01-10T23:47:20+08:00'))[:2] == (True, None)
    assert check_operating_window(_dt('2027-01-11T00:40:00+08:00'))[:2] == (False, 'trial_expired')


# ---------- Loopback Fake Gateway + Real `_worker.py` Subprocess Tests ----------

def _start_fake_gateway(handler_fn):
    captured_requests: list[dict] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            raw = self.rfile.read(length)
            body = json.loads(raw.decode('utf-8'))
            captured_requests.append({
                'path': self.path,
                'auth': self.headers.get('Authorization'),
                'body': body,
            })
            status, headers, resp_bytes, delay = handler_fn(len(captured_requests), body)
            if delay:
                time.sleep(delay)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if resp_bytes:
                self.wfile.write(resp_bytes)

        def log_message(self, _fmt, *_args):
            return

    server = HTTPServer(('127.0.0.1', 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f'http://127.0.0.1:{port}', captured_requests


def test_real_worker_locks_contract_rejects_length_redirect_429_and_wall_timeout(tmp_path):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
    cards = [fixture['cards'][0], fixture['cards'][1]]
    base = tmp_path.resolve()
    site_dir = base / 'site'
    _build_synthetic_site(site_dir, cards=cards)

    # 1. finish_reason == "length" WITH VALID JSON MUST BE REJECTED & keep full est_reserve!
    valid_stage1_json = json.dumps(cards[0]['verified_candidate'], ensure_ascii=False)

    def _length_handler(_n, _body):
        payload = {
            'choices': [{'finish_reason': 'length', 'message': {'content': valid_stage1_json}}],
            'usage': {'prompt_tokens': 500, 'completion_tokens': 100, 'total_tokens': 600},
        }
        return 200, {'Content-Type': 'application/json'}, json.dumps(payload).encode('utf-8'), 0.0

    srv, url, reqs = _start_fake_gateway(_length_handler)
    try:
        arch = base / 'arch-len'
        priv = base / 'priv-len'
        log_f = base / 'logs-len' / 'learn-map.jsonl'
        _write_enabled(arch)
        res = run_learn_map(
            mode='extract',
            site_data_dir=site_dir,
            archive_dir=arch,
            private_dir=priv,
            log_path=log_f,
            logs_dir=base / 'logs-len',
            env={'REBANG_AI_GATEWAY_URL': url, 'REBANG_AI_GATEWAY_TOKEN': 'tok-test-secret'},
            now=_dt('2026-12-28T10:40:00+08:00'),
            allow_test_clock=True,
            allow_loopback=True,
            throttle_seconds=0.0,
        )
        assert res['extracted_count'] == 0
        assert any('finish_length' in r['reason'] for r in res['rejected'])
        # Assert exact request contract sent by _worker.py
        assert len(reqs) >= 1
        sent = reqs[0]['body']
        assert sent['model'] == MODEL == '3.8-flash'
        assert sent['reasoning_effort'] == REASONING_EFFORT == 'low'
        assert sent['stream'] is False
        assert sent['response_format'] == {'type': 'json_object'}
        assert 'thinking' not in sent
        # Verify full est_reserve was retained in ledger (NOT dropped to 600!)
        ledger = load_ledger(arch)
        s1_entries = [e for e in ledger['entries'] if e['stage'] == 'stage1']
        assert s1_entries[0]['charged_tokens'] == s1_entries[0]['est_reserve']
        assert s1_entries[0]['charged_tokens'] > 600
    finally:
        srv.shutdown()
        srv.server_close()

    # 2. HTTP 429 aborts immediately (0 retries, 0 second call) and logs 429 so next run preflight blocks
    def _429_handler(_n, _body):
        payload = {'error': {'code': 'RATE_LIMIT_EXCEEDED'}}
        return 429, {'Content-Type': 'application/json'}, json.dumps(payload).encode('utf-8'), 0.0

    srv2, url2, reqs2 = _start_fake_gateway(_429_handler)
    try:
        arch2 = base / 'arch-429'
        priv2 = base / 'priv-429'
        logs2 = base / 'logs-429'
        log2 = logs2 / 'learn-map.jsonl'
        _write_enabled(arch2)
        res2 = run_learn_map(
            mode='extract',
            site_data_dir=site_dir,
            archive_dir=arch2,
            private_dir=priv2,
            log_path=log2,
            logs_dir=logs2,
            env={'REBANG_AI_GATEWAY_URL': url2, 'REBANG_AI_GATEWAY_TOKEN': 'tok-test'},
            now=_dt('2026-12-28T10:40:00+08:00'),
            allow_test_clock=True,
            allow_loopback=True,
            throttle_seconds=0.0,
        )
        assert len(reqs2) == 1  # Zero retries, immediately aborted before 2nd article!
        assert res2['halted_reason'] == 'http_429_abort'

        # Subsequent run 5 minutes later MUST skip via 2h preflight reading learn-map.jsonl!
        res2b = run_learn_map(
            mode='extract',
            site_data_dir=site_dir,
            archive_dir=arch2,
            private_dir=priv2,
            log_path=log2,
            logs_dir=logs2,
            env={'REBANG_AI_GATEWAY_URL': url2, 'REBANG_AI_GATEWAY_TOKEN': 'tok-test'},
            now=_dt('2026-12-28T10:45:00+08:00'),
            allow_test_clock=True,
            allow_loopback=True,
            throttle_seconds=0.0,
        )
        assert res2b['status'] == 'skipped' and res2b['reason'] == 'preflight_gateway_degraded'
        assert len(reqs2) == 1
    finally:
        srv2.shutdown()
        srv2.server_close()

    # 3. HTTP 302 redirect forbidden & slow server killed by wall_timeout
    def _redirect_handler(_n, _body):
        return 302, {'Location': 'https://evil.example/steal'}, b'', 0.0

    srv3, url3, _ = _start_fake_gateway(_redirect_handler)
    try:
        arch3 = base / 'arch-redir'
        _write_enabled(arch3)
        res3 = run_learn_map(
            mode='extract',
            site_data_dir=site_dir,
            archive_dir=arch3,
            private_dir=base / 'priv-redir',
            log_path=base / 'logs-redir' / 'learn-map.jsonl',
            logs_dir=base / 'logs-redir',
            env={'REBANG_AI_GATEWAY_URL': url3, 'REBANG_AI_GATEWAY_TOKEN': 'tok-test'},
            now=_dt('2026-12-28T10:40:00+08:00'),
            allow_test_clock=True,
            allow_loopback=True,
            throttle_seconds=0.0,
        )
        assert any('redirect_forbidden' in r['reason'] for r in res3['rejected'])
    finally:
        srv3.shutdown()
        srv3.server_close()

    def _slow_handler(_n, _body):
        return 200, {'Content-Type': 'application/json'}, b'{}', 3.0

    srv4, url4, _ = _start_fake_gateway(_slow_handler)
    try:
        arch4 = base / 'arch-slow'
        _write_enabled(arch4)
        res4 = run_learn_map(
            mode='extract',
            site_data_dir=site_dir,
            archive_dir=arch4,
            private_dir=base / 'priv-slow',
            log_path=base / 'logs-slow' / 'learn-map.jsonl',
            logs_dir=base / 'logs-slow',
            env={'REBANG_AI_GATEWAY_URL': url4, 'REBANG_AI_GATEWAY_TOKEN': 'tok-test'},
            now=_dt('2026-12-28T10:40:00+08:00'),
            allow_test_clock=True,
            allow_loopback=True,
            throttle_seconds=0.0,
            wall_timeout=0.4,
        )
        assert any('timeout' in r['reason'] for r in res4['rejected'])
    finally:
        srv4.shutdown()
        srv4.server_close()


# ---------- Source Consistency, Mid-Run Recheck, and Private Isolation ----------

def test_site_consistency_rejects_fixture_and_mismatched_publication_id(tmp_path):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
    cards = [fixture['cards'][0], fixture['cards'][1]]
    base = tmp_path.resolve()
    arch = base / 'arch'
    priv = base / 'priv'
    _write_enabled(arch)

    # 1. meta.fixture == True rejected
    site_fix = base / 'site-fixture'
    _build_synthetic_site(site_fix, cards=cards, fixture_flag=True)
    res_fix = run_learn_map(
        mode='extract',
        site_data_dir=site_fix,
        archive_dir=arch,
        private_dir=priv,
        log_path=base / 'logs' / 'learn-map.jsonl',
        logs_dir=base / 'logs',
        now=_dt('2026-12-28T10:40:00+08:00'),
        allow_test_clock=True,
        caller=lambda _: pytest.fail('must not call gateway on fixture site'),
    )
    assert res_fix['status'] == 'skipped' and res_fix['reason'] == 'fixture_site_rejected'

    # 2. Mixed publication_id on merged.json rejected
    site_mix = base / 'site-mixed'
    _build_synthetic_site(site_mix, cards=cards, pub_id='pub-A')
    merged_path = site_mix / 'channel' / 'tools' / 'merged.json'
    merged_doc = json.loads(merged_path.read_text(encoding='utf-8'))
    merged_doc['publication_id'] = 'pub-STALE'
    merged_path.write_text(json.dumps(merged_doc), encoding='utf-8')
    res_mix = run_learn_map(
        mode='extract',
        site_data_dir=site_mix,
        archive_dir=arch,
        private_dir=priv,
        log_path=base / 'logs' / 'learn-map.jsonl',
        logs_dir=base / 'logs',
        now=_dt('2026-12-28T10:40:00+08:00'),
        allow_test_clock=True,
        caller=lambda _: pytest.fail('must not call gateway on mixed publication_id'),
    )
    assert res_mix['status'] == 'skipped' and res_mix['reason'] == 'publication_id_mismatch'


def test_mid_run_switch_removal_and_private_isolation_guards(tmp_path):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
    cards = [fixture['cards'][0], fixture['cards'][1]]
    base = tmp_path.resolve()
    site_dir = base / 'site'
    _build_synthetic_site(site_dir, cards=cards)
    arch = base / 'arch'
    priv = base / 'priv'
    enabled_file = _write_enabled(arch)

    calls = 0

    def _caller(req):
        nonlocal calls
        calls += 1
        # Delete ENABLED right after first call (Stage 1) -> Stage 2 MUST NOT execute!
        if calls == 1 and enabled_file.exists():
            enabled_file.unlink()
        return {
            'ok': True,
            'finish_reason': 'stop',
            'parsed_content': cards[0]['verified_candidate'],
            'usage': {'prompt_tokens': 500, 'completion_tokens': 80, 'total_tokens': 580},
        }

    res = run_learn_map(
        mode='extract',
        site_data_dir=site_dir,
        archive_dir=arch,
        private_dir=priv,
        log_path=base / 'logs' / 'learn-map.jsonl',
        logs_dir=base / 'logs',
        now=_dt('2026-12-28T10:40:00+08:00'),
        allow_test_clock=True,
        throttle_seconds=0.0,
        caller=_caller,
    )
    assert calls == 1
    assert res['halted_reason'] == 'disabled_mid_run'
    assert res['extracted_count'] == 0

    # Private directory overlap or symlink MUST be rejected!
    with pytest.raises(PrivateIsolationError, match='overlapping_private_dir'):
        save_private_suggestions(
            arch / 'war-room-private',
            issue_date='2026-12-29',
            suggestions=[],
            provenance=make_provenance(),
            now=_dt('2026-12-29T10:40:00+08:00'),
            forbidden_overlap_dirs=(arch,),
        )

    real_priv = base / 'real-priv'
    real_priv.mkdir(mode=0o700)
    link_priv = base / 'link-priv'
    link_priv.symlink_to(real_priv)
    with pytest.raises(PrivateIsolationError):
        save_private_suggestions(
            link_priv,
            issue_date='2026-12-29',
            suggestions=[],
            provenance=make_provenance(),
            now=_dt('2026-12-29T10:40:00+08:00'),
        )


# ---------- Full Extract -> Assemble -> Frozen `write_learn_map_site_data()` Flow ----------

def test_full_extract_assemble_and_site_projection_with_cascade_cleanup(tmp_path):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
    # Use A02 (T1, 2026-12-22) on page-1 and A05 (T2, 2026-12-20) in merged.json (both inside 13d window on 12-28 & 12-29)
    card_t1 = fixture['cards'][1]  # A02 (T1)
    card_t2 = fixture['cards'][4]  # A05 (T2)
    cards = [card_t1, card_t2]

    base = tmp_path.resolve()
    site_dir = base / 'site-in'
    live_items = _build_synthetic_site(site_dir, cards=cards, put_second_in_merged=True)
    arch = base / 'learn-map'
    priv = base / 'learn-map-private'
    logs_dir = base / 'logs'
    log_file = logs_dir / 'learn-map.jsonl'
    enabled_path = _write_enabled(arch)

    PRIVATE_MARKER = 'PRIVATE_WAR_ROOM_ONLY_MARKER_XYZ'

    # 1. Day 1 (2026-12-28): Extract both articles (including merged.json item!)
    card_by_title = {c['title']: c for c in cards}

    def _extract_caller(req):
        user_text = req['messages'][1]['content']
        if req['stage'] == 'stage1':
            for title, c in card_by_title.items():
                if title in user_text:
                    return {
                        'ok': True,
                        'finish_reason': 'stop',
                        'parsed_content': c['verified_candidate'],
                        'usage': {'prompt_tokens': 700, 'completion_tokens': 90, 'total_tokens': 790},
                    }
        elif req['stage'] == 'stage2':
            return {
                'ok': True,
                'finish_reason': 'stop',
                'parsed_content': {'verdict': 'pass', 'issues': [], 'summary': '忠实原段'},
                'usage': {'prompt_tokens': 850, 'completion_tokens': 55, 'total_tokens': 905},
            }
        raise AssertionError(f'Unexpected stage {req["stage"]}')

    res_ext = run_learn_map(
        mode='extract',
        site_data_dir=site_dir,
        archive_dir=arch,
        private_dir=priv,
        log_path=log_file,
        logs_dir=logs_dir,
        now=_dt('2026-12-28T10:40:00+08:00'),
        allow_test_clock=True,
        throttle_seconds=0.0,
        caller=_extract_caller,
    )
    assert res_ext['status'] == 'ok'
    assert res_ext['extracted_count'] == 2
    assert set(res_ext['extracted_ids']) == {card_t1['item_id'], card_t2['item_id']}

    # 2. Day 2 (2026-12-29): Assemble (Stage 3a + 3b + 3c)
    def _assemble_caller(req):
        stage = req['stage']
        if stage == 'stage3a':
            return {
                'ok': True,
                'finish_reason': 'stop',
                'parsed_content': {
                    'subtopic_evolutions': {
                        'T1': {
                            'evolution_summary': 'Transformer 并非终点，循环机制正借助混合架构与 SSM 线性层卷土重来。',
                            'evidence_refs': [{'aid': 'A01', 'para_idx': 0}, {'aid': 'A01', 'para_idx': 2}],
                        },
                        'T2': {
                            'evolution_summary': '针对长程任务，Agent 侧将质量管控升级为脚本硬门禁与独立验证以保障准确性。',
                            'evidence_refs': [{'aid': 'A02', 'para_idx': 1}],
                        },
                        'T3': None,
                        'T4': None,
                        'T5': None,
                    },
                    'top_takeaways': [
                        {
                            'title': '以混合架构演进与脚本硬门禁双轮提升智能体工程可靠性',
                            'why_now': '基础模型探索循环机制与 SSM 混合架构的同时，Agent 长程任务已将质量管控升级为脚本硬门禁与独立验证。',
                            'evidence_refs': [{'aid': 'A01', 'para_idx': 0}, {'aid': 'A01', 'para_idx': 2}, {'aid': 'A02', 'para_idx': 1}],
                        }
                    ],
                    'keyword_index': [
                        {'keyword': '脚本硬门禁', 'brief': '用脚本硬门禁与独立验证替代口头规范。', 'aids': ['A02']},
                        {'keyword': '循环机制', 'brief': '循环机制与 SSM 混合架构卷土重来。', 'aids': ['A01']},
                    ],
                },
                'usage': {'prompt_tokens': 1200, 'completion_tokens': 300, 'total_tokens': 1500},
            }
        if stage == 'stage3b':
            return {
                'ok': True,
                'finish_reason': 'stop',
                'parsed_content': {
                    'reviews': [
                        {'id': 'EVO:T1', 'verdict': 'pass', 'issues': []},
                        {'id': 'EVO:T2', 'verdict': 'pass', 'issues': []},
                        {'id': 'TK1', 'verdict': 'pass', 'issues': []},
                        {'id': 'KW1', 'verdict': 'pass', 'issues': []},
                        {'id': 'KW2', 'verdict': 'pass', 'issues': []},
                    ]
                },
                'usage': {'prompt_tokens': 1400, 'completion_tokens': 120, 'total_tokens': 1520},
            }
        if stage == 'stage3c':
            return {
                'ok': True,
                'finish_reason': 'stop',
                'parsed_content': {
                    'suggestions': [
                        {
                            'title': '落实脚本硬门禁验收',
                            'observed_facts': 'Agent 侧将质量管控从要求模型遵守规范升级为脚本硬门禁与独立验证。',
                            'suggestion': f'在交付前挂载只读确定性门禁脚本（{PRIVATE_MARKER}）。',
                            'evidence_refs': [{'aid': 'A02', 'para_idx': 1}],
                        }
                    ]
                },
                'usage': {'prompt_tokens': 1100, 'completion_tokens': 150, 'total_tokens': 1250},
            }
        raise AssertionError(f'Unexpected stage {stage}')

    res_asm = run_learn_map(
        mode='assemble',
        site_data_dir=site_dir,
        archive_dir=arch,
        private_dir=priv,
        log_path=log_file,
        logs_dir=logs_dir,
        now=_dt('2026-12-29T10:40:00+08:00'),
        allow_test_clock=True,
        throttle_seconds=0.0,
        caller=_assemble_caller,
    )
    assert res_asm['status'] == 'ok'
    assert res_asm['article_count'] == 2
    assert res_asm['takeaway_count'] == 1
    assert res_asm['keyword_count'] == 2
    assert res_asm['private_suggestions_count'] == 1

    latest_path = arch / 'issues' / 'latest.json'
    priv_file = priv / '2026-12-29.json'
    assert latest_path.is_file() and priv_file.is_file()
    assert stat.S_IMODE(priv.lstat().st_mode) == 0o700
    assert stat.S_IMODE(priv_file.lstat().st_mode) == 0o600
    assert PRIVATE_MARKER in priv_file.read_text(encoding='utf-8')
    # ZERO private marker leak in public archive or logs!
    assert PRIVATE_MARKER not in latest_path.read_text(encoding='utf-8')
    assert PRIVATE_MARKER not in log_file.read_text(encoding='utf-8')
    assert PRIVATE_MARKER not in json.dumps(res_asm, ensure_ascii=False)

    # 3. Frozen pure projection `write_learn_map_site_data()` — full pass (with poisoned sibling file untouched!)
    (arch / 'issues' / 'poison.json').write_text('{bad json', encoding='utf-8')
    out_data = base / 'site-out' / 'data'
    stamp = {'built_at': '2026-12-29T11:05:00+08:00', 'blogger_revision': 'blog-rev-1'}
    pub = {'publication_id': 'pub-abc123'}

    proj_ok = write_learn_map_site_data(
        out_data,
        latest_path,
        live_items,
        enabled_path=enabled_path,
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_ok['available'] is True and proj_ok['expired'] is False
    assert proj_ok['published_articles'] == 2 and proj_ok['dropped_articles'] == 0
    assert proj_ok['learn_map_issue_date'] == '2026-12-29'
    assert len(proj_ok['learn_map_digest']) == 64

    site_doc = json.loads((out_data / 'learn-map.json').read_text(encoding='utf-8'))
    assert site_doc['schema'] == SITE_DATA_SCHEMA
    assert site_doc['expires_at'] == TRIAL_END_ISO
    assert contains_forbidden_output_keys(site_doc) is None
    assert PRIVATE_MARKER not in (out_data / 'learn-map.json').read_text(encoding='utf-8')
    assert 'orig_para' not in (out_data / 'learn-map.json').read_text(encoding='utf-8')
    assert len(site_doc['issue']['subtopics']) == 5
    assert len(site_doc['issue']['top_takeaways']) == 1
    assert len(site_doc['issue']['keyword_index']) == 2

    # 4. Cascade cleanup: drop A01 (or mutate its body hash) -> A02 keeps aid='A02' (NO renumbering!),
    #    T1 evolution + TK1 (depends on A01+A02) + KW2 (depends on A01) revoked; T2 evolution & KW1 survive!
    reduced_live = {card_t2['item_id']: live_items[card_t2['item_id']]}
    proj_cas = write_learn_map_site_data(
        base / 'site-out-cas' / 'data',
        latest_path,
        reduced_live,
        enabled_path=enabled_path,
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_cas['available'] is True and proj_cas['published_articles'] == 1 and proj_cas['dropped_articles'] == 1
    cas_doc = json.loads((base / 'site-out-cas' / 'data' / 'learn-map.json').read_text(encoding='utf-8'))
    st_by_id = {s['id']: s for s in cas_doc['issue']['subtopics']}
    assert st_by_id['T1']['articles'] == [] and st_by_id['T1']['evolution_summary'] is None
    assert [a['aid'] for a in st_by_id['T2']['articles']] == ['A02']  # NOT renumbered!
    assert st_by_id['T2']['evolution_summary'] is not None
    assert cas_doc['issue']['top_takeaways'] == []  # TK1 depended on dropped A01 -> revoked!
    assert [k['keyword'] for k in cas_doc['issue']['keyword_index']] == ['脚本硬门禁']

    # 5. All articles dropped -> degrades to valid empty shell
    proj_zero = write_learn_map_site_data(
        base / 'site-out-zero' / 'data',
        latest_path,
        {},
        enabled_path=enabled_path,
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_zero['available'] is False and proj_zero['issue_date'] is None
    zero_doc = json.loads((base / 'site-out-zero' / 'data' / 'learn-map.json').read_text(encoding='utf-8'))
    assert zero_doc['available'] is False and zero_doc['issue'] is None and zero_doc['expires_at'] == TRIAL_END_ISO

    # 6. Expiry boundary (1s before vs exact 2027-01-11T00:00:00+08:00 & UTC equivalent) + naive now raises!
    with pytest.raises(ValueError, match='timezone_required'):
        write_learn_map_site_data(
            base / 'site-naive' / 'data',
            latest_path,
            live_items,
            enabled_path=enabled_path,
            stamp=stamp,
            publication=pub,
            now=datetime(2026, 12, 29, 11, 5, 0),
        )

    for exp_now in (_dt('2027-01-11T00:00:00+08:00'), _dt('2027-01-10T16:00:00Z')):
        proj_exp = write_learn_map_site_data(
            base / 'site-exp' / 'data',
            latest_path,
            live_items,
            enabled_path=enabled_path,
            stamp=stamp,
            publication=pub,
            now=exp_now,
        )
        assert proj_exp['available'] is False and proj_exp['expired'] is True

    # 7. Missing ENABLED, symlinked latest.json, and hardlinked latest.json -> valid empty shell!
    proj_dis = write_learn_map_site_data(
        base / 'site-dis' / 'data',
        latest_path,
        live_items,
        enabled_path=base / 'no-such-enabled',
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_dis['available'] is False and proj_dis['reason'] == 'disabled'

    sym_latest = base / 'sym-latest.json'
    sym_latest.symlink_to(latest_path)
    proj_sym = write_learn_map_site_data(
        base / 'site-sym' / 'data',
        sym_latest,
        live_items,
        enabled_path=enabled_path,
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_sym['available'] is False and 'symlink' in (proj_sym['reason'] or '')

    hard_latest = arch / 'issues' / 'hard-latest.json'
    os.link(latest_path, hard_latest)
    try:
        proj_hl = write_learn_map_site_data(
            base / 'site-hl' / 'data',
            hard_latest,
            live_items,
            enabled_path=enabled_path,
            stamp=stamp,
            publication=pub,
            now=_dt('2026-12-29T11:05:00+08:00'),
        )
        assert proj_hl['available'] is False and 'hard_link' in (proj_hl['reason'] or '')
    finally:
        hard_latest.unlink()

    # 8. Future issue_date rejected -> empty shell
    future_issue = json.loads(latest_path.read_text(encoding='utf-8'))
    future_issue['issue_date'] = '2026-12-30'
    future_path = base / 'future-latest.json'
    future_path.write_text(json.dumps(future_issue, ensure_ascii=False), encoding='utf-8')
    proj_fut = write_learn_map_site_data(
        base / 'site-fut' / 'data',
        future_path,
        live_items,
        enabled_path=enabled_path,
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_fut['available'] is False and proj_fut['reason'] == 'issue_date_out_of_range'

    # 9. Ancestor symlink on issue_path -> empty shell
    sym_parent = base / 'sym-issues-dir'
    sym_parent.symlink_to(arch / 'issues')
    proj_anc = write_learn_map_site_data(
        base / 'site-anc' / 'data',
        sym_parent / 'latest.json',
        live_items,
        enabled_path=enabled_path,
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_anc['available'] is False and 'symlink' in (proj_anc['reason'] or '')

    # 10. Tampered live content_hash drops affected article & cascades
    tampered_live = dict(live_items)
    mutated_t1 = json.loads(json.dumps(live_items[card_t1['item_id']]))
    mutated_t1['blocks'][0]['text'] += '（已修改正文）'
    tampered_live[card_t1['item_id']] = mutated_t1
    assert compute_content_hash(mutated_t1) != compute_content_hash(live_items[card_t1['item_id']])
    proj_mut = write_learn_map_site_data(
        base / 'site-mut' / 'data',
        latest_path,
        tampered_live,
        enabled_path=enabled_path,
        stamp=stamp,
        publication=pub,
        now=_dt('2026-12-29T11:05:00+08:00'),
    )
    assert proj_mut['available'] is True and proj_mut['published_articles'] == 1 and proj_mut['dropped_articles'] == 1


def test_duplicate_key_gateway_content_manifest_provenance_and_test_clock_guard(tmp_path):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
    cards = [fixture['cards'][1]]
    base = tmp_path.resolve()
    site_dir = base / 'site'
    _build_synthetic_site(site_dir, cards=cards, put_second_in_merged=False)

    # 1. --allow-test-clock against official non-loopback gateway MUST be refused
    arch_off = base / 'arch-official'
    _write_enabled(arch_off)
    res_off = run_learn_map(
        mode='extract',
        site_data_dir=site_dir,
        archive_dir=arch_off,
        private_dir=base / 'priv-official',
        log_path=base / 'logs-off' / 'learn-map.jsonl',
        logs_dir=base / 'logs-off',
        env={'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com', 'REBANG_AI_GATEWAY_TOKEN': 'tok-official'},
        now=_dt('2026-12-28T10:40:00+08:00'),
        allow_test_clock=True,
        allow_loopback=False,
    )
    assert res_off['status'] == 'error' and res_off['reason'] == 'test_clock_requires_isolated_mode'

    # 2. Duplicate-key JSON returned inside gateway content MUST be rejected by _worker.py
    dup_content = '{"subtopic_id":"T1","subtopic_id":"T2","quote_para_idx":0,"evidence_para_idxs":[0],"quote":"x","insight":"y"}'

    def _dup_handler(_n, _body):
        payload = {
            'choices': [{'finish_reason': 'stop', 'message': {'content': dup_content}}],
            'usage': {'prompt_tokens': 400, 'completion_tokens': 60, 'total_tokens': 460},
        }
        return 200, {'Content-Type': 'application/json'}, json.dumps(payload).encode('utf-8'), 0.0

    srv, url, _ = _start_fake_gateway(_dup_handler)
    try:
        arch_dup = base / 'arch-dup'
        _write_enabled(arch_dup)
        res_dup = run_learn_map(
            mode='extract',
            site_data_dir=site_dir,
            archive_dir=arch_dup,
            private_dir=base / 'priv-dup',
            log_path=base / 'logs-dup' / 'learn-map.jsonl',
            logs_dir=base / 'logs-dup',
            env={'REBANG_AI_GATEWAY_URL': url, 'REBANG_AI_GATEWAY_TOKEN': 'tok-test'},
            now=_dt('2026-12-28T10:40:00+08:00'),
            allow_test_clock=True,
            allow_loopback=True,
            throttle_seconds=0.0,
        )
        assert res_dup['extracted_count'] == 0
        assert any('duplicate_json_key' in r['reason'] for r in res_dup['rejected'])
    finally:
        srv.shutdown()
        srv.server_close()

    # 3. Verified Pages manifest mismatch blocks with 0 requests; exact byte match passes
    bad_manifest = base / 'bad-meta.json'
    bad_manifest.write_text('{"schema":"rebang.site-meta/1","publication_id":"wrong"}', encoding='utf-8')
    arch_man = base / 'arch-man'
    _write_enabled(arch_man)
    res_man = run_learn_map(
        mode='extract',
        site_data_dir=site_dir,
        archive_dir=arch_man,
        private_dir=base / 'priv-man',
        log_path=base / 'logs-man' / 'learn-map.jsonl',
        logs_dir=base / 'logs-man',
        verified_pages_manifest=bad_manifest,
        now=_dt('2026-12-28T10:40:00+08:00'),
        allow_test_clock=True,
        caller=lambda _: pytest.fail('must not call on pages manifest mismatch'),
    )
    assert res_man['status'] == 'skipped' and res_man['reason'] == 'pages_manifest_mismatch'

    # 4. Incompatible provenance cache ignored during assemble (0 requests)
    arch_prov = base / 'arch-prov'
    _write_enabled(arch_prov)
    art_dir = arch_prov / 'articles'
    art_dir.mkdir(parents=True)
    (art_dir / ('a' * 24 + '.json')).write_text(
        json.dumps({
            'schema': 'rebang.learn-map-article/1',
            'trial_id': TRIAL_ID,
            'item_id': cards[0]['item_id'],
            'content_hash': 'x',
            'provenance': {'trial_id': TRIAL_ID, 'code_sha': 'old', 'model': 'flash-lite', 'prompt_version': 'old', 'verify_version': 'old'},
        }),
        encoding='utf-8',
    )
    res_prov = run_learn_map(
        mode='assemble',
        site_data_dir=site_dir,
        archive_dir=arch_prov,
        private_dir=base / 'priv-prov',
        log_path=base / 'logs-prov' / 'learn-map.jsonl',
        logs_dir=base / 'logs-prov',
        now=_dt('2026-12-29T10:40:00+08:00'),
        allow_test_clock=True,
        caller=lambda _: pytest.fail('must not assemble incompatible provenance cache'),
    )
    assert res_prov['status'] == 'skipped' and res_prov['reason'] == 'no_verified_articles'
