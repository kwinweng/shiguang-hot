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
    MIN_WINDOW_DAYS,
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
from rebang.events_shadow.__main__ import build_parser, main as cli_main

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


def _write_healthy_brief_log(repo_root: Path, now: datetime = NOW_SAFE) -> Path:
    brief_log = repo_root / 'var' / 'rebang' / 'logs' / 'brief.jsonl'
    brief_log.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps({
            'date': now.date().isoformat(),
            'status': 'skipped',
            'reason': 'before_window',
            'model': 'deepseek-flash',
            'at': (now - timedelta(hours=5)).isoformat(timespec='seconds'),
        }, ensure_ascii=False),
        json.dumps({
            'date': now.date().isoformat(),
            'status': 'ok',
            'reason': None,
            'model': '3.8-flash',
            'provider': 'ai-gateway',
            'at': (now - timedelta(hours=4)).isoformat(timespec='seconds'),
        }, ensure_ascii=False),
        json.dumps({
            'date': now.date().isoformat(),
            'status': 'cached',
            'reason': 'already_generated',
            'model': 'deepseek-flash',
            'at': (now - timedelta(minutes=40)).isoformat(timespec='seconds'),
        }, ensure_ascii=False),
    ]
    brief_log.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return brief_log


def _build_synthetic_repo(
    tmp_path: Path,
    now: datetime = NOW_SAFE,
    *,
    with_brief_log: bool = True,
) -> Path:
    """构造与 Mini 生产同构的隔离仓库根目录 <tmp>/checkout（含 site-v11/data 与 var/rebang/logs）。"""
    repo_root = tmp_path / 'checkout'
    site_data = repo_root / 'site-v11' / 'data'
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

    if with_brief_log:
        _write_healthy_brief_log(repo_root, now=now)
    return repo_root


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
# B1. 生产 CLI 彻底收口：移除 6 个绕过参数 + 仅允许收紧配额与 --dry-run
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'forbidden_args',
    [
        ['--now', '2026-12-22T10:45:00+08:00'],
        ['--window-days', '1'],
        ['--output-dir', '/tmp/bypass'],
        ['--site-data', '/tmp/bypass'],
        ['--brief-log', '/tmp/fake-brief.jsonl'],
        ['--translate-log', '/tmp/fake-translate.log'],
        ['--allow-loopback'],
    ],
)
def test_b1_production_cli_rejects_removed_bypass_flags(forbidden_args: list[str]) -> None:
    proc = subprocess.run(
        [sys.executable, '-m', 'rebang.events_shadow', *forbidden_args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert 'unrecognized arguments' in proc.stderr


@pytest.mark.parametrize(
    'bad_budget_args',
    [
        ['--max-runs', '5'],
        ['--max-runs', '0'],
        ['--max-tokens', '180001'],
        ['--max-tokens', '0'],
        ['--max-single-tokens', '42001'],
        ['--max-single-tokens', '0'],
    ],
)
def test_b1_production_cli_rejects_budget_exceeding_hard_caps(bad_budget_args: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli_main(bad_budget_args)
    assert excinfo.value.code == 2


def test_b1_production_cli_accepts_tightening_flags_and_dry_run_exits_zero() -> None:
    parser = build_parser()
    parsed = parser.parse_args([
        '--max-runs', '2',
        '--max-tokens', '50000',
        '--max-single-tokens', '10000',
        '--dry-run',
    ])
    assert parsed.max_runs == 2
    assert parsed.max_tokens == 50000
    assert parsed.max_single_tokens == 10000
    assert parsed.dry_run is True

    # 子进程实跑 --dry-run（零副作用、不改动工作树、退出 0）
    env = {
        **os.environ,
        'REBANG_AI_GATEWAY_URL': '',
        'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY,
    }
    proc = subprocess.run(
        [sys.executable, '-m', 'rebang.events_shadow', '--max-runs', '2', '--dry-run'],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout.strip())
    assert payload['deepseek_fallback_disabled'] is True
    assert TEST_TOKEN not in proc.stdout
    assert TEST_DEEPSEEK_KEY not in proc.stdout


# ---------------------------------------------------------------------------
# B2. run_shadow() 强硬不变量：window_days >= 3 与硬顶配额不可突破
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('bad_window_days', [0, 1, 2, -3, True])
def test_b2_run_shadow_rejects_window_days_less_than_3(tmp_path: Path, bad_window_days: Any) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    called = {'n': 0}
    res = run_shadow(
        root=repo_root,
        now=NOW_SAFE,
        window_days=bad_window_days,
        caller=lambda _p: (called.__setitem__('n', called['n'] + 1) or {'events': []}, {}),
    )
    assert res['status'] == 'skipped'
    assert res['reason'] == 'invalid_window_days'
    assert called['n'] == 0
    assert not (repo_root / 'var' / 'rebang' / 'events-shadow' / 'ledger.json').exists()
    assert MIN_WINDOW_DAYS == 3


@pytest.mark.parametrize(
    'kwargs',
    [
        {'max_runs': 5},
        {'max_runs': 0},
        {'max_runs': True},
        {'max_tokens': 180_001},
        {'max_tokens': 0},
        {'max_tokens_per_run': 42_001},
        {'max_tokens_per_run': 0},
    ],
)
def test_b2_run_shadow_rejects_budget_caps_above_hard_limits(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    called = {'n': 0}
    res = run_shadow(
        root=repo_root,
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('n', called['n'] + 1) or {'events': []}, {}),
        **kwargs,
    )
    assert res['status'] == 'skipped'
    assert res['reason'] == 'invalid_budget_config'
    assert called['n'] == 0


# ---------------------------------------------------------------------------
# B3. output_dir 强白名单：必须落于 <root>/var/rebang/events-shadow 且禁写 site-v11/data
# ---------------------------------------------------------------------------
def test_b3_output_dir_blocks_site_data_and_outside_without_creating_lock_or_log(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    site_data = repo_root / 'site-v11' / 'data'
    before_snap = _snapshot_tree(site_data)

    # 1) 指向 site-v11/data 本身：严禁创建 .shadow.lock / runs.jsonl
    res_site = run_shadow(root=repo_root, output_dir=site_data, now=NOW_SAFE)
    assert res_site['status'] == 'skipped'
    assert res_site['reason'] == 'output_dir_site_data_forbidden'
    assert not (site_data / '.shadow.lock').exists()
    assert not (site_data / 'runs.jsonl').exists()
    assert _snapshot_tree(site_data) == before_snap

    # 2) 指向 site-v11/data 子目录：连目录都不能建
    site_sub = site_data / 'shadow-leak'
    res_sub = run_shadow(root=repo_root, output_dir=site_sub, now=NOW_SAFE)
    assert res_sub['status'] == 'skipped'
    assert res_sub['reason'] == 'output_dir_site_data_forbidden'
    assert not site_sub.exists()
    assert _snapshot_tree(site_data) == before_snap

    # 3) 指向仓库外或其他目录：严禁创建任何文件
    outside = tmp_path / 'outside-shadow'
    res_out = run_shadow(root=repo_root, output_dir=outside, now=NOW_SAFE)
    assert res_out['status'] == 'skipped'
    assert res_out['reason'] == 'output_dir_outside_allowed_root'
    assert not outside.exists()

    # 4) 符号链接绕过：events-shadow/escape -> site-v11/data
    allowed_parent = repo_root / 'var' / 'rebang' / 'events-shadow'
    allowed_parent.mkdir(parents=True, exist_ok=True)
    sym_escape = allowed_parent / 'escape'
    sym_escape.symlink_to(site_data)
    res_sym = run_shadow(root=repo_root, output_dir=sym_escape, now=NOW_SAFE)
    assert res_sym['status'] == 'skipped'
    assert res_sym['reason'] == 'output_dir_symlink_forbidden'
    assert _snapshot_tree(site_data) == before_snap


# ---------------------------------------------------------------------------
# B4. site_data 强白名单：必须 resolve() 严格等于 <root>/site-v11/data
# ---------------------------------------------------------------------------
def test_b4_site_data_strict_canonical_whitelist(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)

    private_in = repo_root / 'var' / 'rebang' / 'in'
    private_in.mkdir(parents=True)
    res_in = run_shadow(root=repo_root, site_data_dir=private_in, now=NOW_SAFE)
    assert res_in['status'] == 'skipped'
    assert res_in['reason'] == 'site_data_dir_not_canonical'

    fake_tg_db = repo_root / 'tg.db'
    fake_tg_db.write_bytes(b'sqlite')
    res_db = run_shadow(root=repo_root, site_data_dir=fake_tg_db, now=NOW_SAFE)
    assert res_db['status'] == 'skipped'
    assert res_db['reason'] == 'site_data_dir_not_canonical'

    # 子目录与任意外部目录一律拒绝（白名单锁死）
    res_child = run_shadow(root=repo_root, site_data_dir=repo_root / 'site-v11' / 'data' / 'channel', now=NOW_SAFE)
    assert res_child['status'] == 'skipped'
    assert res_child['reason'] == 'site_data_dir_not_canonical'

    other_dir = tmp_path / 'fake-site-data'
    other_dir.mkdir()
    res_other = run_shadow(root=repo_root, site_data_dir=other_dir, now=NOW_SAFE)
    assert res_other['status'] == 'skipped'
    assert res_other['reason'] == 'site_data_dir_not_canonical'

    # 将 <root>/site-v11/data 换成指向私密目录的 symlink -> 拒绝
    repo2 = tmp_path / 'checkout-sym'
    _write_healthy_brief_log(repo2, now=NOW_SAFE)
    secret_dir = repo2 / 'var' / 'rebang' / 'in'
    secret_dir.mkdir(parents=True)
    (repo2 / 'site-v11').mkdir(parents=True)
    (repo2 / 'site-v11' / 'data').symlink_to(secret_dir)
    res_sym = run_shadow(root=repo2, now=NOW_SAFE)
    assert res_sym['status'] == 'skipped'
    assert res_sym['reason'] == 'site_data_symlink_forbidden'


# ---------------------------------------------------------------------------
# B5. brief.jsonl 缺失即 fail-closed + 默认翻译日志不可覆盖 + Mini 生产默认值 100% 放行
# ---------------------------------------------------------------------------
def test_b5_missing_or_symlink_brief_log_is_fail_closed(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path, with_brief_log=False)
    called = {'n': 0}

    # brief.jsonl 缺失 -> fail-closed 拒发
    res_missing = run_shadow(
        root=repo_root,
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('n', called['n'] + 1) or {'events': []}, {}),
    )
    assert res_missing['status'] == 'skipped'
    assert res_missing['reason'] == 'preflight_brief_log_missing'
    assert res_missing['deepseek_fallback_disabled'] is True
    assert called['n'] == 0
    assert not (repo_root / 'var' / 'rebang' / 'events-shadow' / 'ledger.json').exists()

    # brief.jsonl 为 symlink -> fail-closed 拒发
    decoy = tmp_path / 'decoy-brief.jsonl'
    decoy.write_text(json.dumps({'at': NOW_SAFE.isoformat(), 'status': 'ok'}) + '\n', encoding='utf-8')
    brief_path = repo_root / 'var' / 'rebang' / 'logs' / 'brief.jsonl'
    brief_path.parent.mkdir(parents=True, exist_ok=True)
    brief_path.symlink_to(decoy)
    res_sym = run_shadow(
        root=repo_root,
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('n', called['n'] + 1) or {'events': []}, {}),
    )
    assert res_sym['status'] == 'skipped'
    assert res_sym['reason'] == 'preflight_brief_log_missing'
    assert called['n'] == 0

    # 企图通过传非规范 brief_log_path 绕过 -> 拒绝
    brief_path.unlink()
    _write_healthy_brief_log(repo_root, now=NOW_SAFE)
    res_noncanon = run_shadow(
        root=repo_root,
        brief_log_path=decoy,
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('n', called['n'] + 1) or {'events': []}, {}),
    )
    assert res_noncanon['status'] == 'skipped'
    assert res_noncanon['reason'] == 'brief_log_not_canonical'
    assert called['n'] == 0


def test_b5_default_translate_logs_cannot_be_overridden_by_clean_extra_log(tmp_path: Path) -> None:
    # 场景 A：Mini 生产默认 deepseek-usage.jsonl 出现降级，即使调用方传了干净的 translate_log_paths 也必须熔断
    repo_root = _build_synthetic_repo(tmp_path)
    clean_extra = tmp_path / 'clean-translate.log'
    clean_extra.write_text('2026-12-22 10:20:00 translate exit=0\n', encoding='utf-8')

    ds_usage = repo_root / 'var' / 'rebang' / 'logs' / 'deepseek-usage.jsonl'
    ds_usage.write_text(
        json.dumps({
            'at': (NOW_SAFE - timedelta(minutes=25)).strftime('%Y-%m-%dT%H:%M:%S+0800'),
            'provider': 'ai-gateway+deepseek-fallback',
            'gateway_fallbacks': 1,
            'gateway_fallback_reasons': {'http_429_budget_exceeded': 1},
        }) + '\n',
        encoding='utf-8',
    )
    called = {'n': 0}
    res_a = run_shadow(
        root=repo_root,
        translate_log_paths=[clean_extra],
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('n', called['n'] + 1) or {'events': []}, {}),
    )
    assert res_a['status'] == 'skipped'
    assert res_a['reason'] == 'preflight_gateway_degraded'
    assert called['n'] == 0

    # 场景 B：Mini 同级父目录 ../log/translate.log 出现 429，即使传入干净额外日志也必须熔断
    ds_usage.unlink()
    mini_sibling_log = tmp_path / 'log' / 'translate.log'
    mini_sibling_log.parent.mkdir(parents=True, exist_ok=True)
    mini_sibling_log.write_text(
        '2026-12-22 10:20:05 {"event": "gateway_fallback", "http_status": 429, "circuit_tripped": true}\n',
        encoding='utf-8',
    )
    res_b = run_shadow(
        root=repo_root,
        translate_log_paths=[clean_extra],
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('n', called['n'] + 1) or {'events': []}, {}),
    )
    assert res_b['status'] == 'skipped'
    assert res_b['reason'] == 'preflight_gateway_degraded'
    assert called['n'] == 0


def test_b5_mini_production_defaults_and_healthy_logs_pass_100_percent(tmp_path: Path) -> None:
    """用 Mini 生产完整默认目录与真实日志格式构造合成样本，验证 100% 放行（零误拦）。"""
    repo_root = _build_synthetic_repo(tmp_path)

    # 真实 Mini 生产格式 1：checkout/var/rebang/logs/deepseek-usage.jsonl（gateway_fallbacks=0）
    ds_usage = repo_root / 'var' / 'rebang' / 'logs' / 'deepseek-usage.jsonl'
    ds_usage.write_text(
        json.dumps({
            'model': 'flash-lite',
            'provider': 'ai-gateway',
            'gateway_model': 'flash-lite',
            'fallback_model': 'deepseek-flash',
            'gateway_fallbacks': 0,
            'gateway_fallback_reasons': {},
            'done': 18,
            'selected': 18,
            'failed': 0,
            'errors': {},
            'at': (NOW_SAFE - timedelta(minutes=25)).strftime('%Y-%m-%dT%H:%M:%S+0800'),
        }, ensure_ascii=False) + '\n',
        encoding='utf-8',
    )

    # 真实 Mini 生产格式 2：checkout/../log/translate.log（带时间戳前缀的健康 JSON 汇总 + exit=0）
    mini_sibling_log = tmp_path / 'log' / 'translate.log'
    mini_sibling_log.parent.mkdir(parents=True, exist_ok=True)
    mini_sibling_log.write_text(
        '2026-12-22 10:20:05 {"model": "flash-lite", "provider": "ai-gateway", '
        '"gateway_fallbacks": 0, "gateway_fallback_reasons": {}, "done": 18, "errors": {}}\n'
        '2026-12-22 10:20:05 translate exit=0\n',
        encoding='utf-8',
    )

    # 1) --dry-run 语义（全部默认路径，100% 放行且不写账本/不建输出目录）
    res_dry = run_shadow(root=repo_root, now=NOW_SAFE, dry_run=True, env={})
    assert res_dry['status'] == 'dry_run'
    assert res_dry['reason'] is None
    assert res_dry['preflight']['ok'] is True
    assert 'brief_log' in res_dry['preflight']['checked_sources']
    assert 'deepseek_usage_log' in res_dry['preflight']['checked_sources']
    assert 'mini_sibling_translate_log' in res_dry['preflight']['checked_sources']
    assert not (repo_root / 'var' / 'rebang' / 'events-shadow').exists()

    # 2) 全默认路径实跑（仅注入 loopback 网关），100% 放行并产出 run/review/ledger
    model_reply = {
        'events': [
            {
                'title': '谷歌开源新一代端侧模型',
                'summary': '官博、媒体与博主同步报道实测表现。',
                'item_ids': ['google-blog:model-launch', 'ifanr:edge-report', 'x-dotey:edge-1'],
            }
        ]
    }
    with _LoopbackServer(_ok_gateway_responder(model_reply, total_tokens=1100)) as srv:
        res_ok = run_shadow(
            root=repo_root,
            now=NOW_SAFE,
            env={
                'REBANG_AI_GATEWAY_URL': srv.base_url,
                'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
            },
            allow_loopback=True,
        )
    assert res_ok['status'] == 'ok'
    assert Path(res_ok['run_json']).is_file()
    assert Path(res_ok['review_md']).is_file()
    assert (repo_root / 'var' / 'rebang' / 'events-shadow' / 'ledger.json').is_file()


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
        (datetime(2026, 12, 22, 2, 45, 0, tzinfo=timezone.utc), True),
        (datetime(2026, 12, 22, 2, 35, 0, tzinfo=timezone.utc), False),
    ],
)
def test_safe_time_window_boundaries(dt: datetime, expected: bool) -> None:
    assert is_within_safe_window(dt) is expected


def test_outside_time_window_refuses_gateway_and_records_skipped(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    out_dir = repo_root / 'var' / 'rebang' / 'events-shadow'
    called = {'count': 0}

    def _boom_caller(_payload):
        called['count'] += 1
        return {'events': []}, {'total_tokens': 100}

    outside_dt = datetime(2026, 12, 22, 10, 20, 0, tzinfo=BEIJING)
    res = run_shadow(
        root=repo_root,
        now=outside_dt,
        caller=_boom_caller,
    )
    assert res['status'] == 'skipped'
    assert res['reason'] == 'outside_time_window'
    assert res['deepseek_fallback_disabled'] is True
    assert called['count'] == 0
    assert not (out_dir / 'ledger.json').exists()
    log_lines = (out_dir / 'runs.jsonl').read_text(encoding='utf-8').splitlines()
    assert len(log_lines) == 1
    assert json.loads(log_lines[0])['reason'] == 'outside_time_window'


# ---------------------------------------------------------------------------
# 2. 降级预检熔断（brief.jsonl + 翻译日志 + 过期日志放行）
# ---------------------------------------------------------------------------
def test_preflight_trips_on_recent_brief_gateway_fallback(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path, with_brief_log=False)
    brief_log = repo_root / 'var' / 'rebang' / 'logs' / 'brief.jsonl'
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
        root=repo_root,
        now=NOW_SAFE,
        caller=lambda _p: (called.__setitem__('count', called['count'] + 1) or {'events': []}, {}),
    )
    assert res['status'] == 'skipped'
    assert res['reason'] == 'preflight_gateway_degraded'
    assert called['count'] == 0
    assert not (repo_root / 'var' / 'rebang' / 'events-shadow' / 'ledger.json').exists()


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
    repo_root = _build_synthetic_repo(tmp_path)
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
        res = run_shadow(root=repo_root, now=dt, caller=_fake_caller)
        assert res['status'] == 'ok'
        created_files.append(Path(res['run_json']))
        created_files.append(Path(res['review_md']))

    res_5th = run_shadow(
        root=repo_root,
        now=NOW_SAFE + timedelta(minutes=5),
        caller=_fake_caller,
    )
    assert res_5th['status'] == 'skipped'
    assert res_5th['reason'] == 'ledger_max_runs_exceeded'
    assert calls['n'] == 4

    for path in created_files:
        assert path.is_file()


def test_ledger_caps_180k_tokens_and_42k_single_run_and_corrupted_ledger(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    out_dir = repo_root / 'var' / 'rebang' / 'events-shadow'
    out_dir.mkdir(parents=True, exist_ok=True)
    calls = {'n': 0}

    def _fake_caller(_payload):
        calls['n'] += 1
        return {'events': []}, {'total_tokens': 1000}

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
    res_180k = run_shadow(root=repo_root, now=NOW_SAFE, caller=_fake_caller)
    assert res_180k['status'] == 'skipped'
    assert res_180k['reason'] == 'ledger_max_tokens_exceeded'
    assert calls['n'] == 0

    (out_dir / 'ledger.json').unlink()
    res_single = run_shadow(root=repo_root, now=NOW_SAFE, max_tokens_per_run=50, caller=_fake_caller)
    assert res_single['status'] == 'skipped'
    assert res_single['reason'] == 'single_run_token_cap_exceeded'
    assert calls['n'] == 0

    (out_dir / 'ledger.json').write_text('{corrupted json', encoding='utf-8')
    res_corrupt = run_shadow(root=repo_root, now=NOW_SAFE, caller=_fake_caller)
    assert res_corrupt['status'] == 'skipped'
    assert res_corrupt['reason'] == 'ledger_corrupted'
    assert calls['n'] == 0


# ---------------------------------------------------------------------------
# 4. 本地 loopback 网关：正常 / 429 / 302 / >2MB / 无代理 / 禁 thinking / 零 DeepSeek / 脱敏
# ---------------------------------------------------------------------------
def test_loopback_gateway_success_end_to_end_and_zero_site_write(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    site_data = repo_root / 'site-v11' / 'data'
    before_snap = _snapshot_tree(site_data)

    model_reply = {
        'events': [
            {
                'title': '谷歌开源新一代端侧模型引发多方实测',
                'summary': '官方发布后，科技媒体与 X 博主同步验证本地离线推理表现。',
                'item_ids': [
                    'google-blog:model-launch',
                    'ifanr:edge-report',
                    'x-dotey:edge-1',
                    'hallucinated-id-999',
                    'openai-blog:rel-1',
                    'ifanr:edge-report',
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
            root=repo_root,
            now=NOW_SAFE,
            env=env,
            allow_loopback=True,
        )

    assert ALLOW_DEEPSEEK_FALLBACK is False
    assert res['status'] == 'ok'
    assert res['model'] == 'flash-lite'
    assert res['provider'] == 'ai-gateway'
    assert res['deepseek_fallback_disabled'] is True

    assert len(srv.requests) == 1
    req = srv.requests[0]
    assert req['path'] == '/v1/chat/completions'
    assert req['headers']['authorization'] == f'Bearer {TEST_TOKEN}'
    assert req['body']['model'] == 'flash-lite'
    assert 'thinking' not in req['body']

    user_payload = json.loads(req['body']['messages'][1]['content'])
    sent_ids = {it['item_id'] for it in user_payload['items']}
    assert sent_ids == {'google-blog:model-launch', 'ifanr:edge-report', 'x-dotey:edge-1'}
    assert 'openai-blog:rel-1' not in sent_ids
    assert 'ifanr:rel-2' not in sent_ids

    run_json_path = Path(res['run_json'])
    review_md_path = Path(res['review_md'])
    assert run_json_path.parent.name == '2026-12-22'
    assert run_json_path.name.startswith('run-') and run_json_path.suffix == '.json'
    assert review_md_path.name.startswith('review-') and review_md_path.suffix == '.md'

    run_doc = json.loads(run_json_path.read_text(encoding='utf-8'))
    assert run_doc['schema'] == SHADOW_SCHEMA
    assert run_doc['all_item_ids_in_input_pool'] is True
    assert run_doc['deepseek_fallback_disabled'] is True

    rule_events = run_doc['comparison']['rule_baseline']
    assert len(rule_events) == 1
    assert set(rule_events[0]['item_ids']) == {'openai-blog:rel-1', 'ifanr:rel-2'}
    assert rule_events[0]['roles'] == ['official', 'media']
    assert rule_events[0]['role_counts'] == {'official': 1, 'media': 1, 'blogger': 0}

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

    md = review_md_path.read_text(encoding='utf-8')
    assert '规则基线 vs 模型归并对照' in md
    assert '< 5%' in md
    assert '< 15%' in md
    assert 'official' in md and 'media' in md and 'blogger' in md
    assert TEST_TOKEN not in md
    assert TEST_DEEPSEEK_KEY not in md

    assert _snapshot_tree(site_data) == before_snap


def test_loopback_429_zero_retry_and_zero_deepseek_fallback(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    out_dir = repo_root / 'var' / 'rebang' / 'events-shadow'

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
        res = run_shadow(root=repo_root, now=NOW_SAFE, env=env, allow_loopback=True)

    assert len(srv.requests) == 1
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
    repo_root = _build_synthetic_repo(tmp_path)

    def _respond_302(_req):
        return 302, {'Location': 'https://evil.example.com/steal'}, b''

    with _LoopbackServer(_respond_302) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
            'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY,
        }
        res = run_shadow(root=repo_root, now=NOW_SAFE, env=env, allow_loopback=True)

    assert len(srv.requests) == 1
    assert res['status'] == 'error'
    assert res['reason'] == 'redirect_forbidden'
    assert res['deepseek_fallback_disabled'] is True


def test_loopback_response_over_2mb_rejected(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    oversized = b'{' + b' ' * (MAX_RESPONSE_BYTES + 128) + b'}'

    def _respond_huge(_req):
        return 200, {'Content-Type': 'application/json'}, oversized

    with _LoopbackServer(_respond_huge) as srv:
        env = {
            'REBANG_AI_GATEWAY_URL': srv.base_url,
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        }
        res = run_shadow(root=repo_root, now=NOW_SAFE, env=env, allow_loopback=True)

    assert len(srv.requests) == 1
    assert res['status'] == 'error'
    assert res['reason'] == 'reply_too_large'
    assert res['deepseek_fallback_disabled'] is True


def test_gateway_url_and_model_strict_whitelist_blocks_deepseek_and_non_flash_lite(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)

    res_ds = run_shadow(
        root=repo_root,
        now=NOW_SAFE,
        env={
            'REBANG_AI_GATEWAY_URL': 'https://api.deepseek.com/v1/chat/completions',
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        },
        allow_loopback=False,
    )
    assert res_ds['status'] == 'error'
    assert res_ds['reason'] == 'invalid_gateway_url'

    res_lb = run_shadow(
        root=repo_root,
        now=NOW_SAFE,
        env={
            'REBANG_AI_GATEWAY_URL': 'http://127.0.0.1:18080/v1/chat/completions',
            'REBANG_AI_GATEWAY_TOKEN': TEST_TOKEN,
        },
        allow_loopback=False,
    )
    assert res_lb['status'] == 'error'
    assert res_lb['reason'] == 'invalid_gateway_url'

    res_model = run_shadow(
        root=repo_root,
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

    res_unconf = run_shadow(
        root=repo_root,
        now=NOW_SAFE,
        env={'REBANG_TRANSLATE_API_KEY': TEST_DEEPSEEK_KEY},
        allow_loopback=False,
    )
    assert res_unconf['status'] == 'skipped'
    assert res_unconf['reason'] == 'gateway_not_configured'
    assert res_unconf['deepseek_fallback_disabled'] is True


# ---------------------------------------------------------------------------
# 5. 输入过滤、规则基线、角色归类、幻觉过滤与无代理/滚动窗口
# ---------------------------------------------------------------------------
def test_load_public_24h_items_filters_stale_and_non_target_files(tmp_path: Path) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    site_data = repo_root / 'site-v11' / 'data'
    items, stats = load_public_24h_items(site_data, now=NOW_SAFE, root=repo_root)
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


def test_loopback_ignores_proxy_env_and_rolling_3d_ledger_expiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_root = _build_synthetic_repo(tmp_path)
    out_dir = repo_root / 'var' / 'rebang' / 'events-shadow'
    out_dir.mkdir(parents=True, exist_ok=True)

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
            root=repo_root,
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
    assert len(ledger_doc['entries']) == 5
