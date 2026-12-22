"""L4-Shadow 离线红队单测（纯本地合成数据 + loopback HTTP server，零外网、零现网写入）。"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from rebang.ai_gateway import MAX_RESPONSE_BYTES
from rebang.events_shadow import (
    ALLOW_DEEPSEEK_FALLBACK,
    DEFAULT_MAX_RUNS,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TOKENS_PER_RUN,
    SHADOW_MODEL,
    SHADOW_SCHEMA,
    check_preflight_logs,
    classify_item_role,
    is_within_safe_window,
    load_public_24h_items,
    render_review_markdown,
    run_rule_baseline,
    run_shadow,
    validate_model_clusters,
)
from rebang.events_shadow.__main__ import main as cli_main

BEIJING = timezone(timedelta(hours=8))
NOW_SAFE = datetime(2026, 12, 22, 10, 45, 0, tzinfo=BEIJING)
TEST_TOKEN = 'test-shadow-gw-token-987654321'
TEST_DEEPSEEK_KEY = 'sk-test-forbidden-deepseek-key-999'


def _write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    snap: dict[str, tuple[int, str]] = {}
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            snap[rel] = (-1, os.readlink(p))
        elif p.is_file():
            raw = p.read_bytes()
            snap[rel] = (len(raw), hashlib.sha256(raw).hexdigest())
    return snap


def _build_synthetic_site_data(tmp_path: Path, now: datetime = NOW_SAFE) -> Path:
    """构造最小合成公开中文 site-v11/data/ 目录，覆盖 official / media / blogger 与规则/非规则条目。"""
    site_data = tmp_path / 'site-v11' / 'data'
    recent_1 = (now - timedelta(hours=2)).isoformat(timespec='seconds')
    recent_2 = (now - timedelta(hours=3)).isoformat(timespec='seconds')
    recent_3 = (now - timedelta(hours=4)).isoformat(timespec='seconds')
    stale_30h = (now - timedelta(hours=30)).isoformat(timespec='seconds')

    # 1) 频道 tools：2 条命中 rebang/site/events.py 规则基线（同 release event_key），1 条官博非规则，1 条超 24h 旧文
    _write_json(
        site_data / 'channel' / 'tools' / 'page-1.json',
        {
            'schema': 'rebang.page/1',
            'channel': 'tools',
            'page': 1,
            'items': [
                {
                    'id': 'openai-blog:rel-1',
                    'kind': 'news',
                    'channel': 'tools',
                    'source_id': 'openai-blog',
                    'source_name': 'OpenAI Blog',
                    'title': 'Acme releases Widget 2.0',
                    'summary': '官方正式发布 Widget 2.0，提升吞吐能力。',
                    'url': 'https://example.com/official/widget-2',
                    'published_at': recent_1,
                },
                {
                    'id': 'google-blog:model-launch',
                    'kind': 'news',
                    'channel': 'tools',
                    'source_id': 'google-blog',
                    'source_name': 'Google Blog',
                    'title': '谷歌宣布新一代端侧模型全面开源',
                    'summary': '官方博客公布端侧推理模型权重与基准评测结果。',
                    'url': 'https://example.com/official/edge-open',
                    'published_at': recent_2,
                },
                {
                    'id': 'google-blog:old-30h',
                    'kind': 'news',
                    'channel': 'tools',
                    'source_id': 'google-blog',
                    'source_name': 'Google Blog',
                    'title': '超过 24 小时的历史旧文不应进入输入池',
                    'summary': '旧文摘要。',
                    'url': 'https://example.com/official/old',
                    'published_at': stale_30h,
                },
            ],
        },
    )

    # 分组冗余文件 g-official-blog/page-1.json 与 merged.json 不应被重复读入
    _write_json(
        site_data / 'channel' / 'tools' / 'g-official-blog' / 'page-1.json',
        {
            'schema': 'rebang.page/1',
            'channel': 'tools',
            'group': 'official-blog',
            'page': 1,
            'items': [
                {
                    'id': 'group-only-ignored:1',
                    'kind': 'news',
                    'channel': 'tools',
                    'source_id': 'google-blog',
                    'source_name': 'Google Blog',
                    'title': '仅存在于分组分页的条目不应被读取',
                    'summary': '摘要',
                    'url': 'https://example.com/group-ignored',
                    'published_at': recent_1,
                },
            ],
        },
    )
    _write_json(
        site_data / 'channel' / 'tools' / 'merged.json',
        {
            'schema': 'rebang.merged/1',
            'channel': 'tools',
            'items': [
                {
                    'id': 'merged-only-ignored:1',
                    'kind': 'news',
                    'channel': 'tools',
                    'source_id': 'google-blog',
                    'source_name': 'Google Blog',
                    'title': 'merged.json 条目不应被读取',
                    'summary': '摘要',
                    'url': 'https://example.com/merged-ignored',
                    'published_at': recent_1,
                },
            ],
        },
    )

    # 2) 频道 tech-ai：1 条媒体命中同一规则基线，1 条媒体非规则（与官博同一事件）
    _write_json(
        site_data / 'channel' / 'tech-ai' / 'page-1.json',
        {
            'schema': 'rebang.page/1',
            'channel': 'tech-ai',
            'source_id': 'ifanr',
            'page': 1,
            'items': [
                {
                    'id': 'ifanr:rel-2',
                    'kind': 'news',
                    'channel': 'tech-ai',
                    'source_id': 'ifanr',
                    'source_name': '爱范儿',
                    'title': 'Acme releases Widget 2.0',
                    'summary': '媒体报道 Acme 正式推出 Widget 2.0 版本。',
                    'url': 'https://example.com/media/widget-2',
                    'published_at': recent_2,
                },
                {
                    'id': 'ifanr:edge-report',
                    'kind': 'news',
                    'channel': 'tech-ai',
                    'source_id': 'ifanr',
                    'source_name': '爱范儿',
                    'title': '谷歌开源新一代端侧模型，可在笔记本离线流畅运行',
                    'summary': '媒体实测端侧模型本地部署速度与内存占用。',
                    'url': 'https://example.com/media/edge-open',
                    'published_at': recent_3,
                },
            ],
        },
    )

    # 3) 博主 x/all/page-1.json：1 条博主解读同一端侧模型事件
    _write_json(
        site_data / 'blogger' / 'x' / 'all' / 'page-1.json',
        {
            'schema': 'rebang.page/1',
            'platform': 'x',
            'key': 'all',
            'page': 1,
            'items': [
                {
                    'id': 'x-dotey:edge-1',
                    'kind': 'post',
                    'channel': None,
                    'source_id': 'x-dotey',
                    'source_name': 'X',
                    'title': '',
                    'summary': '刚在本地跑通谷歌新开源的端侧模型，延迟比上一代降了一半。',
                    'url': 'https://x.com/dotey/status/999',
                    'published_at': recent_1,
                    'blogger': {
                        'platform': 'x',
                        'handle': 'dotey',
                        'display_name': '宝玉',
                    },
                },
            ],
        },
    )
    return site_data


class _LoopbackServer:
    """线程安全的本地 loopback HTTP 桩服务器（不触外网）。"""

    def __init__(self, responder):
        self.responder = responder
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        server_ref = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                raw_body = self.rfile.read(length) if length > 0 else b''
                try:
                    parsed_body = json.loads(raw_body.decode('utf-8')) if raw_body else None
                except ValueError:
                    parsed_body = None
                rec = {
                    'path': self.path,
                    'headers': {k.lower(): v for k, v in self.headers.items()},
                    'body': parsed_body,
                }
                with server_ref._lock:
                    server_ref.requests.append(rec)
                status, headers, payload = server_ref.responder(rec)
                self.send_response(status)
                for hk, hv in headers.items():
                    self.send_header(hk, hv)
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        class ReusableTCPServer(socketserver.TCPServer):
            allow_reuse_address = True

        self._httpd = ReusableTCPServer(('127.0.0.1', 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f'http://127.0.0.1:{self.port}'
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _LoopbackServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=3)


def _ok_gateway_responder(events_payload: dict[str, Any], *, total_tokens: int = 1200):
    def _respond(_req: dict[str, Any]):
        body = {
            'id': 'chatcmpl-shadow-test',
            'choices': [
                {
                    'index': 0,
                    'finish_reason': 'stop',
                    'message': {
                        'role': 'assistant',
                        'content': json.dumps(events_payload, ensure_ascii=False),
                    },
                }
            ],
            'usage': {
                'prompt_tokens': total_tokens - 200,
                'completion_tokens': 200,
                'total_tokens': total_tokens,
            },
        }
        return 200, {'Content-Type': 'application/json'}, json.dumps(body, ensure_ascii=False).encode('utf-8')

    return _respond


# ---------------------------------------------------------------------------
# 1. 硬时间窗（仅北京时间 :40–:55 允许）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ('dt', 'expected'),
    [
        (datetime(2026, 12, 22, 10, 0, 0, tzinfo=BEIJING), False),
        (datetime(2026, 12, 22, 10, 5, 0, tzinfo=BEIJING), False),
        (datetime(2026, 12, 22, 10, 25, 0, tzinfo=BEIJING), False),
        (datetime(2026, 12, 22, 10, 39, 59, tzinfo=BEIJING), False),
        (datetime(2026, 12, 22, 10, 40, 0, tzinfo=BEIJING), True),
        (datetime(2026, 12, 22, 10, 48, 30, tzinfo=BEIJING), True),
        (datetime(2026, 12, 22, 10, 55, 0, tzinfo=BEIJING), True),
        (datetime(2026, 12, 22, 10, 56, 0, tzinfo=BEIJING), False),
        # UTC 02:45Z == 北京时间 10:45+08:00
        (datetime(2026, 12, 22, 2, 45, 0, tzinfo=timezone.utc), True),
        (datetime(2026, 12, 22, 2, 35, 0, tzinfo=timezone.utc), False),
    ],
)
def test_safe_time_window_boundaries(dt: datetime, expected: bool) -> None:
    assert is_within_safe_window(dt) is expected


def test_outside_time_window_refuses_gateway_and_exits_zero(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    called = {'count': 0}

    def _boom_caller(_payload):
        called['count'] += 1
        return {'events': []}, {'total_tokens': 100}

    outside_dt = datetime(2026, 12, 22, 10, 20, 0, tzinfo=BEIJING)
    res = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=outside_dt,
        caller=_boom_caller,
    )
    assert res['status'] == 'skipped'
    assert res['reason'] == 'outside_time_window'
    assert res['deepseek_fallback_disabled'] is True
    assert called['count'] == 0
    assert not (out_dir / 'ledger.json').exists()
    # runs.jsonl 记录了 skipped
    log_lines = (out_dir / 'runs.jsonl').read_text(encoding='utf-8').splitlines()
    assert len(log_lines) == 1
    assert json.loads(log_lines[0])['reason'] == 'outside_time_window'

    # CLI 窗外同样退出 0
    rc = cli_main([
        '--site-data', str(site_data),
        '--output-dir', str(out_dir),
        '--brief-log', str(brief_log),
        '--now', '2026-12-22T10:39:00+08:00',
    ])
    assert rc == 0


# ---------------------------------------------------------------------------
# 2. 降级预检熔断（brief.jsonl + 可选翻译日志）
# ---------------------------------------------------------------------------
def test_preflight_trips_on_recent_brief_gateway_fallback(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    brief_log.parent.mkdir(parents=True, exist_ok=True)
    brief_log.write_text(
        json.dumps({
            'at': (NOW_SAFE - timedelta(hours=1)).isoformat(timespec='seconds'),
            'status': 'ok',
            'provider': 'deepseek-fallback',
            'gateway_fallback': {
                'event': 'gateway_fallback',
                'reason': 'http_429_budget_exceeded',
                'http_status': 429,
                'circuit_tripped': True,
            },
        }) + '\n',
        encoding='utf-8',
    )
    called = {'count': 0}

    res = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('count', called['count'] + 1) or {'events': []}, {}),
    )
    assert res['status'] == 'skipped'
    assert res['reason'] == 'preflight_gateway_degraded'
    assert called['count'] == 0
    assert not (out_dir / 'ledger.json').exists()


def test_preflight_trips_on_translate_usage_and_raw_429_log(tmp_path: Path) -> None:
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    brief_log.parent.mkdir(parents=True, exist_ok=True)
    brief_log.write_text(
        json.dumps({'at': NOW_SAFE.isoformat(timespec='seconds'), 'status': 'ok', 'provider': 'ai-gateway'}) + '\n',
        encoding='utf-8',
    )
    tr_usage = tmp_path / 'logs' / 'translate-usage.jsonl'
    tr_usage.write_text(
        json.dumps({
            'at': (NOW_SAFE - timedelta(minutes=30)).isoformat(timespec='seconds'),
            'gateway_fallbacks': 2,
            'gateway_fallback_reasons': {'http_429_budget_exceeded': 2},
        }) + '\n',
        encoding='utf-8',
    )
    check1 = check_preflight_logs(brief_log_path=brief_log, now=NOW_SAFE)
    assert check1['ok'] is False
    assert check1['reason'] == 'preflight_gateway_degraded'

    # 独立传入 translate.log 含纯文本 429
    tr_usage.unlink()
    tr_log = tmp_path / 'custom-translate.log'
    tr_log.write_text('2026-12-22 10:15:00 ERROR upstream HTTP 429 Too Many Requests\n', encoding='utf-8')
    check2 = check_preflight_logs(brief_log_path=brief_log, translate_log_paths=[tr_log], now=NOW_SAFE)
    assert check2['ok'] is False
    assert check2['reason'] == 'preflight_gateway_degraded'


def test_preflight_ignores_stale_degradation_older_than_24h(tmp_path: Path) -> None:
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    brief_log.parent.mkdir(parents=True, exist_ok=True)
    brief_log.write_text(
        json.dumps({
            'at': (NOW_SAFE - timedelta(hours=30)).isoformat(timespec='seconds'),
            'status': 'degraded',
            'reason': 'http_429_budget_exceeded',
            'http_status': 429,
        }) + '\n',
        encoding='utf-8',
    )
    res = check_preflight_logs(brief_log_path=brief_log, now=NOW_SAFE)
    assert res['ok'] is True


# ---------------------------------------------------------------------------
# 3. 账本硬顶（3 天 max_runs=4、max_tokens=180000、单次 42000、损坏 fail-closed）
# ---------------------------------------------------------------------------
def test_ledger_caps_max_runs_and_preserves_history(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    calls = {'n': 0}

    def _fake_caller(_payload):
        calls['n'] += 1
        return (
            {'events': [{'title': '谷歌开源端侧模型', 'summary': '官博媒体博主同步讨论。', 'item_ids': ['google-blog:model-launch', 'ifanr:edge-report', 'x-dotey:edge-1']}]},
            {'prompt_tokens': 800, 'completion_tokens': 200, 'total_tokens': 1000},
        )

    assert DEFAULT_MAX_RUNS == 4
    assert DEFAULT_MAX_TOKENS == 180_000
    assert DEFAULT_MAX_TOKENS_PER_RUN == 42_000

    created_files: list[Path] = []
    for idx in range(4):
        dt = NOW_SAFE + timedelta(minutes=idx)
        res = run_shadow(
            site_data_dir=site_data,
            output_dir=out_dir,
            brief_log_path=brief_log,
            now=dt,
            caller=_fake_caller,
        )
        assert res['status'] == 'ok'
        created_files.append(Path(res['run_json']))
        created_files.append(Path(res['review_md']))

    # 第 5 次必须触发 max_runs=4 熔断，零调用
    res_5th = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE + timedelta(minutes=5),
        caller=_fake_caller,
    )
    assert res_5th['status'] == 'skipped'
    assert res_5th['reason'] == 'ledger_max_runs_exceeded'
    assert calls['n'] == 4

    # 历史留档文件全部保留不删除
    for path in created_files:
        assert path.is_file()


def test_ledger_caps_180k_tokens_and_42k_single_run_and_corrupted_ledger(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    out_dir.mkdir(parents=True, exist_ok=True)
    calls = {'n': 0}

    def _fake_caller(_payload):
        calls['n'] += 1
        return {'events': []}, {'total_tokens': 1000}

    # 1) 已用 180,000 tokens -> 拒发
    _write_json(
        out_dir / 'ledger.json',
        {
            'schema': 'rebang.events-shadow-ledger/1',
            'entries': [
                {
                    'run_id': 'run-1',
                    'date': '2026-12-21',
                    'at': (NOW_SAFE - timedelta(hours=12)).isoformat(timespec='seconds'),
                    'status': 'ok',
                    'model': SHADOW_MODEL,
                    'counted': True,
                    'prompt_tokens': 150_000,
                    'completion_tokens': 30_000,
                    'total_tokens': 180_000,
                }
            ],
        },
    )
    res_180k = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        caller=_fake_caller,
    )
    assert res_180k['status'] == 'skipped'
    assert res_180k['reason'] == 'ledger_max_tokens_exceeded'
    assert calls['n'] == 0

    # 2) 单次上限硬顶（设置极小 max_tokens_per_run 模拟超单次上限） -> 拒发
    (out_dir / 'ledger.json').unlink()
    res_single = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        max_tokens_per_run=50,
        caller=_fake_caller,
    )
    assert res_single['status'] == 'skipped'
    assert res_single['reason'] == 'single_run_token_cap_exceeded'
    assert calls['n'] == 0

    # 3) 损坏账本 -> fail-closed 拒发
    (out_dir / 'ledger.json').write_text('{corrupted json', encoding='utf-8')
    res_corrupt = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        caller=_fake_caller,
    )
    assert res_corrupt['status'] == 'skipped'
    assert res_corrupt['reason'] == 'ledger_corrupted'
    assert calls['n'] == 0


# ---------------------------------------------------------------------------
# 4. 本地 loopback 网关：正常 / 429 / 302 / >2MB / 禁 thinking / 零 DeepSeek / 脱敏
# ---------------------------------------------------------------------------
def test_loopback_gateway_success_end_to_end_and_zero_site_write(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    before_snap = _snapshot_tree(site_data)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'

    # 模型返回 1 个含幻觉 ID 与重复 ID 的有效簇 + 1 个纯幻觉簇
    model_reply = {
        'events': [
            {
                'title': '谷歌开源新一代端侧模型引发多方实测',
                'summary': '官方发布后，科技媒体与 X 博主同步验证本地离线推理表现。',
                'item_ids': [
                    'google-blog:model-launch',
                    'ifanr:edge-report',
                    'x-dotey:edge-1',
                    'hallucinated-id-999',       # 幻觉 ID，必须被过滤
                    'openai-blog:rel-1',         # 已被规则基线覆盖、未送模型，必须被过滤
                    'ifanr:edge-report',         # 重复 ID，必须被去重
                ],
            },
            {
                'title': '纯幻觉幽灵事件',
                'summary': '全部 ID 均不存在',
                'item_ids': ['ghost-1', 'ghost-2'],
            },
        ]
    }

    with _LoopbackServer(_ok_gateway_responder(model_reply, total_tokens=1500)) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
            'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY,
        }
        res = run_shadow(
            site_data_dir=site_data,
            output_dir=out_dir,
            brief_log_path=brief_log,
            now=NOW_SAFE,
            env=env,
            allow_loopback=True,
        )

    assert ALLOW_DEEPSEEK_FALLBACK is False
    assert res['status'] == 'ok'
    assert res['model'] == 'flash-lite'
    assert res['provider'] == 'ai-gateway'
    assert res['deepseek_fallback_disabled'] is True

    # 精确 1 次请求、路径锁定、模型锁定 flash-lite、绝不发送 thinking 字段
    assert len(srv.requests) == 1
    req = srv.requests[0]
    assert req['path'] == '/v1/chat/completions'
    assert req['headers']['authorization'] == f'Bearer {TEST_TOKEN}'
    assert req['body']['model'] == 'flash-lite'
    assert 'thinking' not in req['body']

    # 规则基线已覆盖条目绝不送入模型
    user_payload = json.loads(req['body']['messages'][1]['content'])
    sent_ids = {it['item_id'] for it in user_payload['items']}
    assert sent_ids == {'google-blog:model-launch', 'ifanr:edge-report', 'x-dotey:edge-1'}
    assert 'openai-blog:rel-1' not in sent_ids
    assert 'ifanr:rel-2' not in sent_ids

    # 产物 run-<ts>.json 与 review-<ts>.md 存在且符合契约
    run_json_path = Path(res['run_json'])
    review_md_path = Path(res['review_md'])
    assert run_json_path.parent.name == '2026-12-22'
    assert run_json_path.name.startswith('run-') and run_json_path.suffix == '.json'
    assert review_md_path.name.startswith('review-') and review_md_path.suffix == '.md'

    run_doc = json.loads(run_json_path.read_text(encoding='utf-8'))
    assert run_doc['schema'] == SHADOW_SCHEMA
    assert run_doc['all_item_ids_in_input_pool'] is True
    assert run_doc['deepseek_fallback_disabled'] is True

    # 规则基线：1 个多条事件（official + media）
    rule_events = run_doc['comparison']['rule_baseline']
    assert len(rule_events) == 1
    assert set(rule_events[0]['item_ids']) == {'openai-blog:rel-1', 'ifanr:rel-2'}
    assert rule_events[0]['roles'] == ['official', 'media']
    assert rule_events[0]['role_counts'] == {'official': 1, 'media': 1, 'blogger': 0}

    # 模型归并：过滤了全部幻觉与越界 ID，保留 official + media + blogger 三类角色
    model_events = run_doc['comparison']['model_clusters']
    assert len(model_events) == 1
    assert model_events[0]['item_ids'] == ['google-blog:model-launch', 'ifanr:edge-report', 'x-dotey:edge-1']
    assert model_events[0]['roles'] == ['official', 'media', 'blogger']
    assert model_events[0]['role_counts'] == {'official': 1, 'media': 1, 'blogger': 1}
    assert set(run_doc['comparison']['dropped_hallucinated_ids']) == {
        'hallucinated-id-999',
        'openai-blog:rel-1',
        'ghost-1',
        'ghost-2',
    }
    assert run_doc['comparison']['dropped_duplicate_ids'] == ['ifanr:edge-report']
    assert run_doc['comparison']['dropped_events_count'] == 1

    # Markdown 抽检表含对照、角色、<5% 错归与 <15% 拆漏核验表，且不含任何凭据
    md = review_md_path.read_text(encoding='utf-8')
    assert '规则基线 vs 模型归并对照' in md
    assert '< 5%' in md
    assert '< 15%' in md
    assert 'official' in md and 'media' in md and 'blogger' in md
    assert TEST_TOKEN not in md
    assert TEST_DEEPSEEK_KEY not in md

    # site-v11/data/ 零写入
    after_snap = _snapshot_tree(site_data)
    assert after_snap == before_snap


def test_loopback_429_zero_retry_and_zero_deepseek_fallback(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'

    def _respond_429(_req):
        payload = json.dumps({
            'error': {
                'code': 'GATEWAY_BUDGET_EXCEEDED',
                'message': f'quota exhausted for token {TEST_TOKEN}',
                'fallback_recommended': True,
            }
        }).encode('utf-8')
        return 429, {'Content-Type': 'application/json'}, payload

    with _LoopbackServer(_respond_429) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
            'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY,
        }
        res = run_shadow(
            site_data_dir=site_data,
            output_dir=out_dir,
            brief_log_path=brief_log,
            now=NOW_SAFE,
            env=env,
            allow_loopback=True,
        )

    assert len(srv.requests) == 1  # 0 重试
    assert res['status'] == 'error'
    assert res['reason'] == 'http_429_budget_exceeded'
    assert res['http_status'] == 429
    assert res['error_code'] == 'GATEWAY_BUDGET_EXCEEDED'
    assert res['deepseek_fallback_disabled'] is True
    serialized = json.dumps(res, ensure_ascii=False)
    assert TEST_TOKEN not in serialized
    assert TEST_DEEPSEEK_KEY not in serialized
    assert TEST_TOKEN not in (out_dir / 'runs.jsonl').read_text(encoding='utf-8')


def test_loopback_302_redirect_forbidden_and_zero_retry(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'

    def _respond_302(_req):
        return 302, {'Location': 'https://evil.example.com/steal'}, b''

    with _LoopbackServer(_respond_302) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
            'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY,
        }
        res = run_shadow(
            site_data_dir=site_data,
            output_dir=out_dir,
            brief_log_path=brief_log,
            now=NOW_SAFE,
            env=env,
            allow_loopback=True,
        )

    assert len(srv.requests) == 1  # 禁重定向 + 0 重试
    assert res['status'] == 'error'
    assert res['reason'] == 'redirect_forbidden'
    assert res['deepseek_fallback_disabled'] is True


def test_loopback_response_over_2mb_rejected(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'

    oversized = b'{' + b' ' * (MAX_RESPONSE_BYTES + 128) + b'}'

    def _respond_huge(_req):
        return 200, {'Content-Type': 'application/json'}, oversized

    with _LoopbackServer(_respond_huge) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        }
        res = run_shadow(
            site_data_dir=site_data,
            output_dir=out_dir,
            brief_log_path=brief_log,
            now=NOW_SAFE,
            env=env,
            allow_loopback=True,
        )

    assert len(srv.requests) == 1
    assert res['status'] == 'error'
    assert res['reason'] == 'reply_too_large'
    assert res['deepseek_fallback_disabled'] is True


def test_gateway_url_and_model_strict_whitelist_blocks_deepseek_and_non_flash_lite(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'

    # 1) 拒绝 DeepSeek URL
    res_ds = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        env={
            'REBANG_AI_GATEWAY_URL': 'https://api.deepseek.com/v1/chat/completions',
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        },
        allow_loopback=False,
    )
    assert res_ds['status'] == 'error'
    assert res_ds['reason'] == 'invalid_gateway_url'

    # 2) 默认 allow_loopback=False 拒绝 loopback
    res_lb = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        env={
            'REBANG_AI_GATEWAY_URL': 'http://127.0.0.1:18080/v1/chat/completions',
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        },
        allow_loopback=False,
    )
    assert res_lb['status'] == 'error'
    assert res_lb['reason'] == 'invalid_gateway_url'

    # 3) 强制锁定 flash-lite，拒绝 3.8-flash
    res_model = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        env={
            'REBANG_AI_GATEWAY_URL': 'https://ai-gw.kwinweng.com/v1/chat/completions',
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
            'REBANG_AI_GATEWAY_SHADOW_MODEL': '3.8-flash',
        },
        allow_loopback=False,
    )
    assert res_model['status'] == 'error'
    assert res_model['reason'] == 'invalid_gateway_model'

    # 4) 未配置网关时跳过并退出 0，即使存在 DeepSeek Key 也绝不降级
    res_unconf = run_shadow(
        site_data_dir=site_data,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
        env={'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY},
        allow_loopback=False,
    )
    assert res_unconf['status'] == 'skipped'
    assert res_unconf['reason'] == 'gateway_not_configured'
    assert res_unconf['deepseek_fallback_disabled'] is True


# ---------------------------------------------------------------------------
# 5. 输入隐私边界与纯函数红队校验
# ---------------------------------------------------------------------------
def test_rejects_private_in_dir_and_tg_db_and_symlinks(tmp_path: Path) -> None:
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'

    private_in = tmp_path / 'var' / 'rebang' / 'in'
    private_in.mkdir(parents=True)
    res_in = run_shadow(
        site_data_dir=private_in,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
    )
    assert res_in['status'] == 'skipped'
    assert res_in['reason'] == 'private_in_dir_forbidden'

    fake_tg_db = tmp_path / 'tg.db'
    fake_tg_db.write_bytes(b'sqlite')
    res_db = run_shadow(
        site_data_dir=fake_tg_db,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
    )
    assert res_db['status'] == 'skipped'
    assert res_db['reason'] == 'private_db_input_forbidden'

    # symlink 目录同样拒绝
    real_site = _build_synthetic_site_data(tmp_path)
    sym_site = tmp_path / 'sym-site-data'
    sym_site.symlink_to(real_site)
    res_sym = run_shadow(
        site_data_dir=sym_site,
        output_dir=out_dir,
        brief_log_path=brief_log,
        now=NOW_SAFE,
    )
    assert res_sym['status'] == 'skipped'
    assert res_sym['reason'] == 'site_data_symlink_forbidden'


def test_load_public_24h_items_filters_stale_and_non_target_files(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    items, stats = load_public_24h_items(site_data, now=NOW_SAFE)
    ids = {it['item_id'] for it in items}
    assert ids == {
        'openai-blog:rel-1',
        'google-blog:model-launch',
        'ifanr:rel-2',
        'ifanr:edge-report',
        'x-dotey:edge-1',
    }
    assert stats['channel_items_24h'] == 4
    assert stats['blogger_items_24h'] == 1
    assert stats['skipped_outside_24h'] == 1

    baseline, uncovered = run_rule_baseline(items)
    assert len(baseline) == 1
    assert set(baseline[0]['item_ids']) == {'openai-blog:rel-1', 'ifanr:rel-2'}
    assert {it['item_id'] for it in uncovered} == {
        'google-blog:model-launch',
        'ifanr:edge-report',
        'x-dotey:edge-1',
    }


def test_role_classification_and_hallucination_validator_and_markdown() -> None:
    assert classify_item_role({'kind': 'news', 'source_id': 'openai-blog'}) == 'official'
    assert classify_item_role({'kind': 'news', 'source_id': 'apple-newsroom'}) == 'official'
    assert classify_item_role({'kind': 'news', 'source_id': 'bbc-world'}) == 'media'
    assert classify_item_role({'kind': 'post', 'source_id': 'x-dotey', 'blogger': {'platform': 'x'}}) == 'blogger'

    sent = [
        {
            'item_id': 'a1',
            'role': 'official',
            'source_name': 'OpenAI Blog',
            'author': 'OpenAI Blog',
            'platform': None,
            'channel': 'tools',
            'title': '官方公告',
            'summary': '摘要A',
            'published_at': '2026-12-22T09:00:00+08:00',
            'url': 'https://example.com/a1',
        },
        {
            'item_id': 'b1',
            'role': 'blogger',
            'source_name': 'X',
            'author': '宝玉',
            'platform': 'x',
            'channel': None,
            'title': '博主实测',
            'summary': '摘要B',
            'published_at': '2026-12-22T09:30:00+08:00',
            'url': 'https://x.com/dotey/status/1',
        },
    ]
    validated = validate_model_clusters(
        {
            'events': [
                {'title': '事件1', 'summary': '总结1', 'item_ids': ['a1', 'fake-1', 123]},
                {'title': '事件2', 'summary': '总结2', 'item_ids': ['a1', 'b1']},
                {'title': '空事件', 'summary': '无有效ID', 'item_ids': ['fake-2']},
            ]
        },
        sent,
    )
    assert [e['item_ids'] for e in validated['model_events']] == [['a1'], ['b1']]
    assert validated['dropped_hallucinated_ids'] == ['fake-1', '123', 'fake-2']
    assert validated['dropped_duplicate_ids'] == ['a1']
    assert validated['dropped_events_count'] == 1

    md = render_review_markdown({
        'run_id': 'run-20261222T104500',
        'generated_at': '2026-12-22T10:45:00+08:00',
        'provider': 'ai-gateway',
        'model': 'flash-lite',
        'deepseek_fallback_disabled': True,
        'all_item_ids_in_input_pool': True,
        'input_stats': {
            'channel_items_24h': 1,
            'blogger_items_24h': 1,
            'total_items_24h': 2,
            'rule_covered_items': 0,
            'uncovered_items': 2,
            'model_sent_items': 2,
            'model_truncated_items': 0,
        },
        'usage': {'prompt_tokens': 100, 'completion_tokens': 50, 'total_tokens': 150},
        'ledger_snapshot': {
            'active_runs': 1,
            'max_runs': 4,
            'active_tokens': 150,
            'max_tokens': 180000,
            'max_tokens_per_run': 42000,
        },
        'comparison': {
            'rule_baseline': [],
            'model_clusters': validated['model_events'],
            'dropped_hallucinated_ids': validated['dropped_hallucinated_ids'],
            'dropped_duplicate_ids': validated['dropped_duplicate_ids'],
            'unclustered_item_ids': [],
        },
        'events': validated['model_events'],
        'rollback_note': '停跑留档，不删除历史文件',
    })
    assert '< 5%' in md
    assert '< 15%' in md
    assert 'fake-1' in md


def test_cli_module_subprocess_exits_zero_and_sanitizes_output(tmp_path: Path) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    env = {
        **os.environ,
        'REBANG_AI_GATEWAY_URL': '',
        'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY,
    }
    proc = subprocess.run(
        [
            sys.executable,
            '-m',
            'rebang.events_shadow',
            '--site-data', str(site_data),
            '--output-dir', str(out_dir),
            '--brief-log', str(brief_log),
            '--now', '2026-12-22T10:45:00+08:00',
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout.strip())
    assert payload['status'] == 'skipped'
    assert payload['reason'] == 'gateway_not_configured'
    assert payload['deepseek_fallback_disabled'] is True
    assert TEST_TOKEN not in proc.stdout
    assert TEST_DEEPSEEK_KEY not in proc.stdout


def test_loopback_ignores_proxy_env_and_rolling_3d_ledger_expiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    out_dir.mkdir(parents=True, exist_ok=True)

    # 4 天前的 4 条历史记录超出 3 天窗口，不应阻断当前运行，且写回账本后仍完整保留
    old_ts = (NOW_SAFE - timedelta(days=4)).isoformat(timespec='seconds')
    _write_json(
        out_dir / 'ledger.json',
        {
            'schema': 'rebang.events-shadow-ledger/1',
            'entries': [
                {
                    'run_id': f'old-{i}',
                    'date': '2026-12-18',
                    'at': old_ts,
                    'status': 'ok',
                    'model': SHADOW_MODEL,
                    'counted': True,
                    'prompt_tokens': 30_000,
                    'completion_tokens': 10_000,
                    'total_tokens': 40_000,
                }
                for i in range(4)
            ],
        },
    )

    # 注入不可达代理环境变量，验证无代理隔离
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:1')

    model_reply = {
        'events': [
            {
                'title': '谷歌开源新一代端侧模型',
                'summary': '多方同步验证。',
                'item_ids': ['google-blog:model-launch', 'ifanr:edge-report'],
            }
        ]
    }
    with _LoopbackServer(_ok_gateway_responder(model_reply, total_tokens=900)) as srv:
        res = run_shadow(
            site_data_dir=site_data,
            output_dir=out_dir,
            brief_log_path=brief_log,
            now=NOW_SAFE,
            env={
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
            },
            allow_loopback=True,
        )

    assert res['status'] == 'ok'
    assert res['ledger']['active_runs'] == 1
    assert res['ledger']['active_tokens'] == 900
    ledger_doc = json.loads((out_dir / 'ledger.json').read_text(encoding='utf-8'))
    assert len(ledger_doc['entries']) == 5  # 4 条历史留档未被删除


def test_cli_cannot_raise_budget_above_hard_cap(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    site_data = _build_synthetic_site_data(tmp_path)
    out_dir = tmp_path / 'events-shadow'
    brief_log = tmp_path / 'logs' / 'brief.jsonl'
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        out_dir / 'ledger.json',
        {
            'schema': 'rebang.events-shadow-ledger/1',
            'entries': [
                {
                    'run_id': f'r-{i}',
                    'date': '2026-12-22',
                    'at': (NOW_SAFE - timedelta(hours=i + 1)).isoformat(timespec='seconds'),
                    'status': 'ok',
                    'model': SHADOW_MODEL,
                    'counted': True,
                    'prompt_tokens': 1000,
                    'completion_tokens': 200,
                    'total_tokens': 1200,
                }
                for i in range(4)
            ],
        },
    )
    rc = cli_main([
        '--site-data', str(site_data),
        '--output-dir', str(out_dir),
        '--brief-log', str(brief_log),
        '--now', '2026-12-22T10:45:00+08:00',
        '--max-runs', '999',
        '--max-tokens', '9999999',
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert out['status'] == 'skipped'
    assert out['reason'] == 'ledger_max_runs_exceeded'

