"""Offline red-team, parity, trickle-timeout, concurrency, and news-sync tests for Wave-2B PR-1."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

import pytest

from rebang.contract.finance_table import table_fallback
from rebang.longform_points import (
    ALLOW_DEEPSEEK_FALLBACK,
    ARCHIVE_RECORD_SCHEMA,
    DEFAULT_WALL_CLOCK_TIMEOUT_SECONDS,
    ENABLED_FILENAME,
    FORBIDDEN_OUTPUT_KEYS,
    LEDGER_FILENAME,
    MAX_COMPLETION_TOKENS,
    MAX_DAILY_TOKENS,
    MAX_PER_DAY,
    MAX_PER_RUN,
    MAX_QUOTE_CHARS,
    MAX_RETRIES,
    MAX_WALL_CLOCK_TIMEOUT_SECONDS,
    MIN_QUOTE_CHARS,
    MODEL,
    SCHEDULE_HOURS,
    SITE_DATA_SCHEMA,
    allowed_slot_indices,
    article_char_count,
    check_preflight_logs,
    compute_content_hash,
    compute_zero_output_health,
    estimate_request_tokens,
    extract_slots,
    load_gateway_config_from_private_file,
    load_ledger,
    prune_archive,
    run_longform_points,
    save_archive_record,
    select_candidates,
    source_quota_key,
    verify_point,
    verify_points_against_item,
)
from rebang.longform_points.generate import SYSTEM_PROMPT, archive_items_dir
from rebang.longform_points.verify import strip_ws
from rebang.site import builder as site_builder
from tests.rebang_site_testdata import envelope, news as make_news_item

ROOT = Path(__file__).resolve().parents[1]
NEWS_SYNC_SCRIPT = ROOT / 'deploy' / 'news-sync.sh'
BEIJING = timezone(timedelta(hours=8))
NOW_14 = datetime(2026, 12, 26, 14, 5, 0, tzinfo=BEIJING)


def _long_blocks(
    title: str,
    *,
    num_paras: int = 8,
    para_len: int = 340,
    include_dup_title: bool = True,
    include_short_noise: bool = True,
) -> list[dict]:
    """Build synthetic Chinese longform blocks (~2,800 chars by default) with rich numbers/dates/Latin tokens."""
    blocks: list[dict] = []
    if include_dup_title:
        blocks.append({'type': 'h', 'text': title})
    if include_short_noise:
        blocks.append({'type': 'p', 'text': '短行提示'})
    blocks.append({'type': 'img', 'src': 'https://img.test/hero.webp', 'alt': '配图'})
    anchors = [
        '在2026年12月26日发布的行业报告中，OpenAI 公布了新一代 GPT-5.2 推理架构，整体吞吐量提升 30.5%，单次调用成本下降 1,200 美元。',
        '与此同时，NVIDIA 宣布 Blackwell 平台已在 2026-12-20 进入全面量产阶段，数据中心算力密度较上代提高 45%，功耗比优化 18.2%。',
        '在开源社区方面，Qwen3-32B 与 DeepSeek-V3 等模型在长上下文基准测试中取得 92.4% 准确率，吸引了超过 650 家企业部署。',
        '供应链调研指出，2026年第四季度全球先进封装产能利用率维持在 88% 以上，台积电 CoWoS 产线订单已排至 2027年第二季度。',
    ]
    filler = '业内分析人士进一步指出，随着企业级工作流逐步向端到端自动化演进，稳定性、可审计性与可验证性正在成为核心选型指标。'
    for idx in range(num_paras):
        base = anchors[idx % len(anchors)]
        text = base
        while len(text) < para_len:
            text += f'第{idx + 1}段补充观察：{filler}'
        blocks.append({'type': 'p', 'text': text[:para_len]})
    return blocks


def _make_long_news(
    item_id: str,
    *,
    source_id: str = 'cna-world',
    channel: str = 'current',
    title: str = '人工智能算力与开源模型年度深度观察报告',
    published_at: datetime = NOW_14 - timedelta(hours=2),
    num_paras: int = 8,
    para_len: int = 340,
    extra: dict | None = None,
) -> dict:
    blocks = _long_blocks(title, num_paras=num_paras, para_len=para_len)
    body = '\n\n'.join(b['text'] for b in blocks if b.get('text'))
    item = {
        'id': item_id,
        'kind': 'news',
        'source_id': source_id,
        'source_name': f'来源-{source_id}',
        'channel': channel,
        'title': title,
        'summary': '深度观察报告摘要，涵盖算力演进与模型基准数据。',
        'body': body,
        'blocks': blocks,
        'url': f'https://example.test/news/{item_id.replace(":", "-")}',
        'published_at': published_at.isoformat(),
        'fetched_at': published_at.isoformat(),
        'lang': 'zh',
        'chinese_release': True,
        'published_at_verified': True,
        'web_body_source': 'article',
    }
    if extra:
        item.update(extra)
    return item


def _make_wechat_post(
    item_id: str,
    *,
    handle: str,
    display_name: str,
    title: str = '公众号深度长文技术架构复盘与数据解析',
    published_at: datetime = NOW_14 - timedelta(hours=1),
    num_paras: int = 8,
    para_len: int = 340,
    extra: dict | None = None,
) -> dict:
    blocks = _long_blocks(title, num_paras=num_paras, para_len=para_len)
    body = '\n\n'.join(b['text'] for b in blocks if b.get('text'))
    item = {
        'id': item_id,
        'kind': 'post',
        'source_id': f'wechat-{handle}',
        'source_name': display_name,
        'title': title,
        'summary': '公众号深度长文摘要。',
        'body': body,
        'blocks': blocks,
        'url': f'https://example.test/wechat/{handle}/{item_id.replace(":", "-")}',
        'published_at': published_at.isoformat(),
        'fetched_at': published_at.isoformat(),
        'lang': 'zh',
        'chinese_release': True,
        'blogger': {
            'platform': 'wechat',
            'handle': handle,
            'display_name': display_name,
        },
    }
    if extra:
        item.update(extra)
    return item


def _write_site_data_fixture(
    site_data: Path,
    items: list[dict],
    *,
    today: str = '2026-12-26',
    brief_item_ids: list[str] | None = None,
    round_item_ids: list[str] | None = None,
) -> None:
    site_data.mkdir(parents=True, exist_ok=True)
    news_items = [it for it in items if it.get('kind') == 'news']
    post_items = [it for it in items if it.get('kind') == 'post']
    id_index: dict[str, str] = {}
    if news_items:
        (site_data / 'channel' / 'current').mkdir(parents=True, exist_ok=True)
        (site_data / 'channel' / 'current' / 'page-1.json').write_text(
            json.dumps({'schema': 'rebang.page/1', 'channel': 'current', 'items': news_items}, ensure_ascii=False),
            encoding='utf-8',
        )
        for it in news_items:
            id_index[it['id']] = 'channel/current/page-1.json'
    if post_items:
        (site_data / 'blogger' / 'wechat' / 'all').mkdir(parents=True, exist_ok=True)
        (site_data / 'blogger' / 'wechat' / 'all' / 'page-1.json').write_text(
            json.dumps({'schema': 'rebang.page/1', 'platform': 'wechat', 'key': 'all', 'items': post_items}, ensure_ascii=False),
            encoding='utf-8',
        )
        for it in post_items:
            id_index[it['id']] = 'blogger/wechat/all/page-1.json'
    (site_data / 'id-index.json').write_text(json.dumps(id_index, ensure_ascii=False), encoding='utf-8')
    if brief_item_ids:
        brief_dir = site_data / 'brief'
        brief_dir.mkdir(parents=True, exist_ok=True)
        (brief_dir / 'index.json').write_text(
            json.dumps({'schema': 'rebang.brief-index/1', 'latest_date': today, 'degraded': False}, ensure_ascii=False),
            encoding='utf-8',
        )
        (brief_dir / f'{today}.json').write_text(
            json.dumps({
                'schema': 'rebang.brief/1',
                'date': today,
                'channels': [{'item_id': iid} for iid in brief_item_ids],
                'groups': [],
            }, ensure_ascii=False),
            encoding='utf-8',
        )
    if round_item_ids:
        (site_data / 'round.json').write_text(
            json.dumps({
                'schema': 'rebang.round/1',
                'items': [{'id': iid} for iid in round_item_ids],
            }, ensure_ascii=False),
            encoding='utf-8',
        )


def _valid_model_reply_for_item(item: dict) -> str:
    slots = extract_slots(item['blocks'])
    allowed = sorted(allowed_slot_indices(item['blocks'], title=item['title']))
    p0 = allowed[0]
    p1 = allowed[1]
    return json.dumps({
        'points': [
            {
                'slot_idx': p0,
                'quote': slots[p0][2:22],
                'point': 'OpenAI 发布 GPT-5.2 推理架构，吞吐量提升 30.5%，单次成本下降 1,200 美元。',
            },
            {
                'slot_idx': p1,
                'quote': slots[p1][4:24],
                'point': 'NVIDIA 的 Blackwell 平台于 2026-12-20 量产，算力密度提高 45%。',
            },
        ]
    }, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 1. Dual-end slot alignment golden fixture (Python _block_texts vs web-v11/lib.js)
# ---------------------------------------------------------------------------

def test_1_golden_slot_parity_python_vs_web_lib_js():
    title = '全球半导体供应链与AI芯片架构深度解析'
    golden_blocks = [
        {'type': 'img', 'src': 'https://img.test/cover.webp', 'alt': '封面图'},
        {'type': 'h', 'text': title},  # slot 0: duplicate title -> excluded from allowed_slots
        {'type': 'p', 'text': '短噪行'},  # slot 1: <15 chars -> excluded
        {'type': 'hr'},  # no slot
        {'type': 'p', 'text': '第一段实质正文内容，包含足够长度的中文描述用于验证槽位编号完全一致。'},  # slot 2
        {'type': 'quote', 'text': '这是一段引语正文，长度超过十五个汉字且应占据独立槽位序号。'},  # slot 3
        {'type': 'ul', 'items': ['短项', '列表第二项长度足够超过十五个字符可以作为有效导读槽位。']},  # slots 4, 5
        {'type': 'ol', 'items': ['有序列表第一项包含完整的中文陈述与关键数据 2026年。']},  # slot 6
        {'type': 'topics', 'items': ['AI', '芯片']},  # no slot
        {'type': 'pre', 'text': '普通预格式化代码块，包含完整中文说明超过十五个字符。'},  # slot 7
    ]

    py_slots = extract_slots(golden_blocks)
    py_allowed = allowed_slot_indices(golden_blocks, title=title)
    assert len(py_slots) == 8
    assert py_allowed == frozenset({2, 3, 5, 6, 7})

    # Run real Node against web-v11/lib.js:annotateBlockTextSlots to assert 1:1 exact slot index parity.
    node_script = r'''
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const libCode = fs.readFileSync(path.join(process.cwd(), 'web-v11/lib.js'), 'utf8');
const sandbox = {window: {}, globalThis: {}};
vm.runInNewContext(libCode, sandbox);
const lib = sandbox.window.RebangLib || sandbox.RebangLib;
const blocks = JSON.parse(process.argv[1]);
const annotated = lib.annotateBlockTextSlots(blocks, {financeTables: false});
const slotMap = [];
for (const b of annotated) {
  if (typeof b._origSlot === 'number') {
    if (b.type === 'ul' || b.type === 'ol') {
      for (let i = 0; i < b.items.length; i++) {
        slotMap.push({slot: b._origSlot + i, text: b.items[i]});
      }
    } else {
      slotMap.push({slot: b._origSlot, text: b.text});
    }
  }
}
process.stdout.write(JSON.stringify(slotMap));
'''
    proc = subprocess.run(
        ['node', '-e', node_script, json.dumps(golden_blocks, ensure_ascii=False)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    js_slot_map = json.loads(proc.stdout)
    assert [(row['slot'], row['text']) for row in js_slot_map] == list(enumerate(py_slots))

    # Finance table articles must be excluded (A10 / B2).
    ftable = {
        'caption': '季度财报',
        'columns': ['项目', '数值'],
        'rows': [[{'text': '营收', 'header': True}, {'text': '100亿', 'header': False}]],
        'note': '单位：元',
    }
    table_blocks = golden_blocks + [{'type': 'pre', 'text': table_fallback(ftable), 'table': ftable}]
    assert allowed_slot_indices(table_blocks, title=title) == frozenset()


# ---------------------------------------------------------------------------
# 2. Red-team hallucination / fabrication / injection / leakage / quote checks
# ---------------------------------------------------------------------------

def test_2_redteam_verification_blocks_all_hallucination_and_injection_classes():
    item = _make_long_news('cna-world:verify-1')
    slots = extract_slots(item['blocks'])
    allowed = allowed_slot_indices(item['blocks'], title=item['title'])
    s0, s1 = sorted(allowed)[:2]
    good_q0 = slots[s0][1:21]
    good_q1 = slots[s1][4:24]

    # Baseline valid points pass and carry ai_summary=True + zero forbidden news-sync keys
    ok_points, _ = verify_points_against_item([
        {
            'slot_idx': s0,
            'quote': good_q0,
            'point': 'OpenAI 于 2026年12月26日 公布 GPT-5.2 架构，吞吐量提升 30.5%，成本下降 1,200 美元。',
        },
        {
            'slot_idx': s1,
            'quote': good_q1,
            'point': 'NVIDIA 在 2026-12-20 量产 Blackwell 平台，算力密度提高 45%。',
        },
    ], item)
    assert len(ok_points) == 2
    assert all(p['ai_summary'] is True for p in ok_points)
    for p in ok_points:
        assert set(p.keys()).isdisjoint(FORBIDDEN_OUTPUT_KEYS)

    # All attack payloads must be deterministically rejected
    attacks = [
        # (a) Number / percentage fabrication & boundary traps
        ('fabricated_percent', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 架构吞吐量提升 300%，大幅领先行业。'}),
        ('truncated_decimal', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 架构吞吐量提升 30%，表现突出。'}),
        ('comma_subnumber', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 架构单次调用成本下降 200 美元。'}),
        ('polarity_flip', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 架构吞吐量变动 -30.5%，引发关注。'}),
        # (b) Date fabrication
        ('fabricated_date', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 于 2026年12月25日 发布最新推理架构。'}),
        ('fabricated_year', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 在 2025年 发布最新推理架构。'}),
        # (c) Latin proper noun fabrication & boundary traps
        ('fabricated_vendor', {'slot_idx': s0, 'quote': good_q0, 'point': 'Anthropic 发布最新推理架构，吞吐量提升 30.5%。'}),
        ('partial_latin_word', {'slot_idx': s0, 'quote': good_q0, 'point': 'AI 新架构吞吐量提升 30.5%，降低调用成本。'}),
        ('cross_slot_latin', {'slot_idx': s0, 'quote': good_q0, 'point': 'NVIDIA 与 OpenAI 合作提升吞吐量 30.5%。'}),
        # (d) URL and HTML injections
        ('http_url', {'slot_idx': s0, 'quote': good_q0, 'point': '详见 https://evil.test/report 披露的架构升级。'}),
        ('proto_rel_url', {'slot_idx': s0, 'quote': good_q0, 'point': '详见 //evil.test/report 披露的架构升级。'}),
        ('fullwidth_latin', {'slot_idx': s0, 'quote': good_q0, 'point': 'Ａｎｔｈｒｏｐｉｃ 发布最新推理架构提升性能。'}),
        ('www_url', {'slot_idx': s0, 'quote': good_q0, 'point': '详见 www.evil.test 披露的架构升级细节。'}),
        ('js_uri', {'slot_idx': s0, 'quote': good_q0, 'point': '点击 javascript:alert(1) 查看 OpenAI 报告。'}),
        ('html_script', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 发布新架构<script>alert(1)</script>提升性能。'}),
        ('html_bold', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 发布<b>关键升级</b>提升吞吐量。'}),
        # (e) English prose leakage (public_text gate)
        ('english_prose', {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI announced a brand new architecture for inference today. 吞吐量提升。'}),
        # (f) Quote tampering: paraphrased, fullwidth normalization attempt (B3), too short, too long, wrong slot
        ('non_substring_quote', {'slot_idx': s0, 'quote': '这是一句模型自行改写的假引文句子', 'point': 'OpenAI 发布新推理架构。'}),
        ('fullwidth_quote', {'slot_idx': s0, 'quote': good_q0.replace('2026', '２０２６'), 'point': 'OpenAI 发布新推理架构。'}),
        ('short_quote', {'slot_idx': s0, 'quote': slots[s0][2:8], 'point': 'OpenAI 发布新推理架构。'}),
        ('long_quote', {'slot_idx': s0, 'quote': slots[s0][:75], 'point': 'OpenAI 发布新推理架构。'}),
        ('wrong_slot_quote', {'slot_idx': s0, 'quote': good_q1, 'point': 'OpenAI 发布新推理架构。'}),
        # (g) Disallowed slot indices
        ('dup_title_slot', {'slot_idx': 0, 'quote': slots[0][:12], 'point': '人工智能算力与开源模型深度观察。'}),
        ('short_noise_slot', {'slot_idx': 1, 'quote': '短行提示短行提示', 'point': '短行提示信息概述。'}),
        ('bool_slot_idx', {'slot_idx': True, 'quote': good_q0, 'point': 'OpenAI 发布新推理架构。'}),
        ('oob_slot_idx', {'slot_idx': 999, 'quote': good_q0, 'point': 'OpenAI 发布新推理架构。'}),
    ]
    for name, payload in attacks:
        cleaned, reason = verify_point(payload, slots, allowed)
        assert cleaned is None, f'attack {name} must be rejected, got {cleaned!r}'
        assert reason is not None

    # < 2 valid points discards the entire article (B7)
    only_one, reasons = verify_points_against_item([
        {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 发布 GPT-5.2 推理架构，吞吐量提升 30.5%。'},
        {'slot_idx': s1, 'quote': good_q1, 'point': 'Anthropic 编造数据增长 999%。'},
    ], item)
    assert only_one == []
    assert 'below_min_points' in reasons

    # > 3 valid points capped at 3; duplicate slot_idx deduplicated
    s2, s3 = sorted(allowed)[2:4]
    four_valid = [
        {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 发布 GPT-5.2 推理架构，吞吐量提升 30.5%。'},
        {'slot_idx': s0, 'quote': good_q0, 'point': 'OpenAI 同槽重复要点应被去重丢弃。'},
        {'slot_idx': s1, 'quote': good_q1, 'point': 'NVIDIA 在 2026-12-20 量产 Blackwell 平台，算力密度提高 45%。'},
        {'slot_idx': s2, 'quote': slots[s2][2:22], 'point': 'Qwen3-32B 与 DeepSeek-V3 在基准测试达到 92.4% 准确率。'},
        {'slot_idx': s3, 'quote': slots[s3][2:22], 'point': '第四季度封装产能利用率维持 88% 以上，订单排至 2027年。'},
    ]
    capped, _ = verify_points_against_item(four_valid, item)
    assert len(capped) == 3
    assert [p['slot_idx'] for p in capped] == [s0, s1, s2]


# ---------------------------------------------------------------------------
# 3. Slow-trickle HTTP response hard wall-clock SIGKILL (<= 30s) & 429/5xx
# ---------------------------------------------------------------------------

def test_3_slow_trickle_http_killed_within_wall_clock_and_keeps_reserved_estimate(tmp_path):
    assert DEFAULT_WALL_CLOCK_TIMEOUT_SECONDS == 30.0
    assert MAX_WALL_CLOCK_TIMEOUT_SECONDS == 30.0
    assert ALLOW_DEEPSEEK_FALLBACK is False
    assert MAX_RETRIES == 0
    assert MODEL == 'flash-lite'

    site_data = tmp_path / 'site' / 'data'
    archive_dir = tmp_path / 'archive'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    item = _make_long_news('cna-world:trickle-1')
    _write_site_data_fixture(site_data, [item])

    stop_server = threading.Event()
    requests_seen = []

    class TrickleHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get('Content-Length', '0') or 0)
            _ = self.rfile.read(length)
            requests_seen.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            try:
                # Drip 1 byte every 0.1s (resets urllib socket timeout, only real wall-clock SIGKILL stops it!)
                for _ in range(200):
                    if stop_server.is_set():
                        break
                    self.wfile.write(b' ')
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass

        def log_message(self, format, *args):  # noqa: A002
            return

    server = ThreadingHTTPServer(('127.0.0.1', 0), TrickleHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        t0 = time.monotonic()
        res = run_longform_points(
            site_data_dir=site_data,
            archive_dir=archive_dir,
            preflight_log_paths=[],
            env={
                'REBANG_AI_GATEWAY_URL': f'http://127.0.0.1:{port}',
                'REBANG_AI_GATEWAY_TOKEN': 'test-token-trickle',
            },
            now=NOW_14,
            wall_timeout=1.5,
            allow_loopback=True,
        )
        elapsed = time.monotonic() - t0
    finally:
        stop_server.set()
        server.shutdown()
        server.server_close()

    assert elapsed < 4.5, f'expected hard wall-clock kill near 1.5s, took {elapsed:.2f}s'
    assert res['status'] == 'error'
    assert res['reason'] == 'wall_timeout'
    assert res['allow_deepseek_fallback'] is False
    assert len(requests_seen) == 1  # 0 retries!

    # Ledger must retain the conservative estimated_tokens and mark item attempted today
    ledger = load_ledger(archive_dir / LEDGER_FILENAME)
    assert len(ledger['entries']) == 1
    entry = ledger['entries'][0]
    assert entry['status'] == 'timeout'
    assert entry['item_id'] == 'cna-world:trickle-1'
    assert entry['total_tokens'] == entry['estimated_tokens']
    assert entry['total_tokens'] == estimate_request_tokens(article_char_count(item))


@pytest.mark.parametrize('http_code', [429, 503])
def test_3b_gateway_429_and_5xx_degrade_silently_without_fallback(tmp_path, http_code):
    site_data = tmp_path / 'site' / 'data'
    archive_dir = tmp_path / 'archive'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    item = _make_long_news(f'cna-world:err-{http_code}')
    _write_site_data_fixture(site_data, [item])

    seen_bodies = []

    class ErrorHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get('Content-Length', '0') or 0)
            seen_bodies.append(json.loads(self.rfile.read(length).decode('utf-8')))
            self.send_response(http_code)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            body = json.dumps({'error': {'code': 'RATE_LIMIT_EXCEEDED', 'fallback_recommended': True}}).encode('utf-8')
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    server = ThreadingHTTPServer(('127.0.0.1', 0), ErrorHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        res = run_longform_points(
            site_data_dir=site_data,
            archive_dir=archive_dir,
            preflight_log_paths=[],
            env={
                'REBANG_AI_GATEWAY_URL': f'http://127.0.0.1:{port}',
                'REBANG_AI_GATEWAY_TOKEN': 'test-token-err',
            },
            now=NOW_14,
            wall_timeout=5.0,
            allow_loopback=True,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res['status'] == 'error'
    assert res['http_status'] == http_code
    assert res['allow_deepseek_fallback'] is False
    assert len(seen_bodies) == 1
    assert seen_bodies[0]['model'] == 'flash-lite'
    assert seen_bodies[0]['max_tokens'] == MAX_COMPLETION_TOKENS
    assert 'thinking' not in seen_bodies[0]


# ---------------------------------------------------------------------------
# 4. Reserve-first ledger: mid-request SIGKILL, 2-process race, midnight rollover, corruption
# ---------------------------------------------------------------------------

def test_4a_ledger_survives_mid_request_sigkill_and_blocks_same_day_retry(tmp_path):
    site_data = tmp_path / 'site' / 'data'
    archive_dir = tmp_path / 'archive'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    item = _make_long_news('cna-world:sigkill-1')
    _write_site_data_fixture(site_data, [item])

    marker_file = tmp_path / 'reserved.flag'
    child_code = f'''
from datetime import datetime, timedelta, timezone
import time
from pathlib import Path
from rebang.longform_points import run_longform_points

def on_reserve(info):
    Path({str(marker_file)!r}).write_text(info['run_id'], encoding='utf-8')

def slow_caller(payload):
    time.sleep(30)
    return '{{}}', {{}}

run_longform_points(
    site_data_dir=Path({str(site_data)!r}),
    archive_dir=Path({str(archive_dir)!r}),
    preflight_log_paths=[],
    now=datetime(2026, 12, 26, 14, 5, 0, tzinfo=timezone(timedelta(hours=8))),
    caller=slow_caller,
    on_after_reserve=on_reserve,
)
'''
    proc = subprocess.Popen(
        [sys.executable, '-c', child_code],
        cwd=ROOT,
        env=dict(os.environ, PYTHONPATH=str(ROOT)),
    )
    try:
        deadline = time.monotonic() + 10.0
        while not marker_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker_file.exists(), 'child did not reach reserve phase'
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # Ledger must remain intact with the reserved entry still counted
    ledger = load_ledger(archive_dir / LEDGER_FILENAME)
    assert len(ledger['entries']) == 1
    assert ledger['entries'][0]['status'] == 'reserved'
    assert ledger['entries'][0]['item_id'] == 'cna-world:sigkill-1'
    assert ledger['entries'][0]['total_tokens'] > 0

    # Later scheduled hour on the SAME day must NOT retry the killed item
    calls = []
    res_later = run_longform_points(
        site_data_dir=site_data,
        archive_dir=archive_dir,
        preflight_log_paths=[],
        now=datetime(2026, 12, 26, 17, 5, 0, tzinfo=BEIJING),
        caller=lambda payload: (calls.append(payload) or _valid_model_reply_for_item(item), {'total_tokens': 1000}),
    )
    assert res_later['status'] == 'skipped'
    assert res_later['reason'] == 'no_eligible_candidates'
    assert calls == []


def test_4b_two_concurrent_processes_share_lock_without_double_spend(tmp_path):
    site_data = tmp_path / 'site' / 'data'
    archive_dir = tmp_path / 'archive'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    items = [
        _make_long_news('cna-world:race-1', source_id='cna-world'),
        _make_long_news('bbc-world:race-2', source_id='bbc-world'),
    ]
    _write_site_data_fixture(site_data, items)

    reply = _valid_model_reply_for_item(items[0])
    child_code = f'''
from datetime import datetime, timedelta, timezone
import json, time
from pathlib import Path
from rebang.longform_points import run_longform_points

def caller(payload):
    time.sleep(0.25)
    return {reply!r}, {{'prompt_tokens': 2500, 'completion_tokens': 250, 'total_tokens': 2750}}

res = run_longform_points(
    site_data_dir=Path({str(site_data)!r}),
    archive_dir=Path({str(archive_dir)!r}),
    preflight_log_paths=[],
    now=datetime(2026, 12, 26, 14, 5, 0, tzinfo=timezone(timedelta(hours=8))),
    caller=caller,
)
print(json.dumps(res, ensure_ascii=False))
'''
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    p1 = subprocess.Popen([sys.executable, '-c', child_code], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    p2 = subprocess.Popen([sys.executable, '-c', child_code], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    out1, _ = p1.communicate(timeout=15)
    out2, _ = p2.communicate(timeout=15)
    assert p1.returncode == 0 and p2.returncode == 0
    r1 = json.loads(out1)
    r2 = json.loads(out2)

    statuses = sorted([r1['status'], r2['status']])
    assert statuses == ['ok', 'skipped'], (r1, r2)
    skipped = r1 if r1['status'] == 'skipped' else r2
    assert skipped['reason'] == 'hour_slot_already_used'
    ledger = load_ledger(archive_dir / LEDGER_FILENAME)
    assert len(ledger['entries']) == 1
    assert ledger['entries'][0]['total_tokens'] == 2750


def test_4c_ledger_beijing_midnight_rollover_and_corrupted_fail_closed(tmp_path):
    assert MAX_DAILY_TOKENS == 55_000
    assert MAX_PER_DAY == 6
    assert MAX_PER_RUN == 1
    assert 6 * estimate_request_tokens(8_000) <= MAX_DAILY_TOKENS

    site_data = tmp_path / 'site' / 'data'
    archive_dir = tmp_path / 'archive'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    morning_pub = datetime(2026, 12, 26, 6, 30, 0, tzinfo=BEIJING)
    items = [
        _make_long_news(f'src{i}:day-item-{i}', source_id=f'src{i}', published_at=morning_pub - timedelta(minutes=i))
        for i in range(8)
    ]
    _write_site_data_fixture(site_data, items)

    # Exhaust all 6 scheduled hours on 2026-12-26
    for idx, hour in enumerate(SCHEDULE_HOURS):
        t = datetime(2026, 12, 26, hour, 5, 0, tzinfo=BEIJING)
        res = run_longform_points(
            site_data_dir=site_data,
            archive_dir=archive_dir,
            preflight_log_paths=[],
            now=t,
            caller=lambda payload, it=items[idx]: (_valid_model_reply_for_item(it), {'total_tokens': 3000}),
        )
        assert res['status'] == 'ok', res

    # Cross Beijing midnight -> 2026-12-27 07:05+08:00 resets daily quota!
    next_day_item = _make_long_news(
        'src-next:item-next',
        source_id='src-next',
        published_at=datetime(2026, 12, 27, 6, 30, 0, tzinfo=BEIJING),
    )
    _write_site_data_fixture(site_data, [next_day_item], today='2026-12-27')
    res_next = run_longform_points(
        site_data_dir=site_data,
        archive_dir=archive_dir,
        preflight_log_paths=[],
        now=datetime(2026, 12, 27, 7, 5, 0, tzinfo=BEIJING),
        caller=lambda payload: (_valid_model_reply_for_item(next_day_item), {'total_tokens': 2900}),
    )
    assert res_next['status'] == 'ok'

    # Corrupted ledger fails closed without overwriting or making requests
    for name, raw_bytes in [
        ('truncated', b'{"schema": "rebang.longform-points-ledger/1", "entries": ['),
        ('non_utf8', b'\xff\xfe\x00\x80'),
        ('bad_schema', json.dumps({'schema': 'wrong/1', 'entries': []}).encode('utf-8')),
    ]:
        bad_dir = tmp_path / f'corrupt-{name}'
        bad_dir.mkdir()
        (bad_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
        ledger_file = bad_dir / LEDGER_FILENAME
        ledger_file.write_bytes(raw_bytes)
        called = []
        r = run_longform_points(
            site_data_dir=site_data,
            archive_dir=bad_dir,
            preflight_log_paths=[],
            now=datetime(2026, 12, 27, 9, 5, 0, tzinfo=BEIJING),
            caller=lambda payload: (called.append(1) or '{}', {}),
        )
        assert r['status'] == 'error'
        assert r['reason'].startswith('ledger_corrupted:')
        assert called == []
        assert ledger_file.read_bytes() == raw_bytes  # untouched!


# ---------------------------------------------------------------------------
# 5. Short-window (2h) timestamped preflight & 3-day zero-output health signal
# ---------------------------------------------------------------------------

def test_5_preflight_2h_timestamped_only_and_3day_zero_output_health(tmp_path):
    log_file = tmp_path / 'translate.log'
    # Untimestamped 429 line AND >2h old timestamped 429 line must BOTH be ignored (A8)!
    old_ts = (NOW_14 - timedelta(hours=2, minutes=15)).isoformat()
    log_file.write_text(
        '\n'.join([
            'ERROR http_429 RATE_LIMIT_EXCEEDED gateway_fallback without timestamp',
            json.dumps({'event': 'gateway_fallback', 'http_status': 429}),  # no timestamp -> ignored
            f'{old_ts} WARN http_429 RATE_LIMIT_EXCEEDED',
            json.dumps({'at': old_ts, 'event': 'gateway_fallback', 'http_status': 429}),
        ]) + '\n',
        encoding='utf-8',
    )
    pf_ok = check_preflight_logs(now=NOW_14, log_paths=[log_file])
    assert pf_ok['ok'] is True

    # Recent (<2h) timestamped 429 blocks run
    recent_ts = (NOW_14 - timedelta(minutes=30)).isoformat()
    log_file.write_text(f'{recent_ts} WARN http_429 RATE_LIMIT_EXCEEDED\n', encoding='utf-8')
    pf_blocked = check_preflight_logs(now=NOW_14, log_paths=[log_file])
    assert pf_blocked['ok'] is False
    assert pf_blocked['reason'] == 'preflight_gateway_degraded'

    # 3 consecutive days of enabled runs with 0 valid outputs triggers zero_output_3d_alert
    archive_dir = tmp_path / 'health-arch'
    archive_dir.mkdir()
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    site_data = tmp_path / 'empty-site' / 'data'
    site_data.mkdir(parents=True)
    for day_offset in (2, 1, 0):
        t = NOW_14 - timedelta(days=day_offset)
        r = run_longform_points(
            site_data_dir=site_data,
            archive_dir=archive_dir,
            preflight_log_paths=[],
            now=t,
        )
        assert r['status'] == 'skipped'

    health = compute_zero_output_health(archive_dir, now=NOW_14)
    assert health['enabled'] is True
    assert health['zero_output_streak_days'] == 3
    assert health['zero_output_3d_alert'] is True
    assert health['status'] == 'alert'
    # Structured JSONL has 3 lines
    runs_lines = (archive_dir / 'runs.jsonl').read_text(encoding='utf-8').splitlines()
    assert len(runs_lines) == 3
    assert json.loads(runs_lines[-1])['zero_output_3d_alert'] is True


# ---------------------------------------------------------------------------
# 6. Default-off zero requests, private_file config, dry-run/manual sample, refresh wiring
# ---------------------------------------------------------------------------

def test_6_default_off_zero_requests_private_file_and_manual_sample(tmp_path):
    site_data = tmp_path / 'site' / 'data'
    item = _make_long_news('cna-world:def-1', published_at=datetime(2026, 12, 26, 2, 0, 0, tzinfo=BEIJING))
    _write_site_data_fixture(site_data, [item])
    archive_dir = tmp_path / 'disabled-archive'  # does not even exist!

    called = []
    res = run_longform_points(
        site_data_dir=site_data,
        archive_dir=archive_dir,
        preflight_log_paths=[],
        now=NOW_14,
        caller=lambda payload: (called.append(1) or '{}', {}),
    )
    assert res['status'] == 'skipped'
    assert res['reason'] == 'disabled'
    assert called == []
    assert not archive_dir.exists()  # zero side effects when disabled!

    # --dry-run-sample works offline without ENABLED and writes nothing
    dry = run_longform_points(
        site_data_dir=site_data,
        archive_dir=archive_dir,
        now=NOW_14,
        dry_run_sample=True,
    )
    assert dry['status'] == 'dry_run'
    assert dry['candidates_preview'][0]['item_id'] == 'cna-world:def-1'
    assert not archive_dir.exists()

    # --manual-sample-dir runs into isolated dir without creating ENABLED
    sample_dir = tmp_path / 'manual-sample'
    man = run_longform_points(
        site_data_dir=site_data,
        archive_dir=archive_dir,
        manual_sample_dir=sample_dir,
        preflight_log_paths=[],
        now=datetime(2026, 12, 26, 3, 0, 0, tzinfo=BEIJING),  # non-schedule hour allowed in manual mode
        caller=lambda payload: (_valid_model_reply_for_item(item), {'total_tokens': 2400}),
    )
    assert man['status'] == 'ok'
    assert not (sample_dir / ENABLED_FILENAME).exists()
    assert not (archive_dir / ENABLED_FILENAME).exists()

    # private_file gateway config loading: 0700 dir + 0600 file succeeds; 0644 rejected; model locked to flash-lite
    priv_dir = tmp_path / 'priv-cfg'
    priv_dir.mkdir(mode=0o700)
    os.chmod(priv_dir, 0o700)
    gw_file = priv_dir / 'ai-gateway.env'
    gw_file.write_text(
        'REBANG_AI_GATEWAY_URL=https://ai-gw.kwinweng.com\n'
        'REBANG_AI_GATEWAY_TOKEN=secret-gw-token-123\n'
        'REBANG_AI_GATEWAY_BRIEF_MODEL=3.8-flash\n',
        encoding='utf-8',
    )
    os.chmod(gw_file, 0o600)
    cfg, err = load_gateway_config_from_private_file(gateway_env_path=gw_file)
    assert err is None and cfg is not None
    assert cfg.model == 'flash-lite'
    assert cfg.url == 'https://ai-gw.kwinweng.com/v1/chat/completions'

    os.chmod(gw_file, 0o644)
    cfg_bad, err_bad = load_gateway_config_from_private_file(gateway_env_path=gw_file)
    assert cfg_bad is None
    assert err_bad == 'gateway_env_rejected:file_mode'

    # tools/rebang_refresh.sh wires optional_step longform_points before step build without shell secrets
    refresh_src = (ROOT / 'tools' / 'rebang_refresh.sh').read_text(encoding='utf-8')
    assert 'optional_step longform_points longform_points' in refresh_src
    assert refresh_src.index('optional_step longform_points') < refresh_src.index('step build build')
    assert '--longform-points-archive var/rebang/longform-points' in refresh_src


# ---------------------------------------------------------------------------
# 7. Schedule hours, value-first priority (brief/round), WeChat per-account dedupe, filters
# ---------------------------------------------------------------------------

def test_7_schedule_hours_value_priority_and_wechat_per_account_quota(tmp_path):
    site_data = tmp_path / 'site' / 'data'
    archive_dir = tmp_path / 'sched-arch'
    archive_dir.mkdir()
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')

    wx_a1 = _make_wechat_post('wx:a1', handle='acct_alpha', display_name='阿尔法号', published_at=NOW_14 - timedelta(minutes=10))
    wx_a2 = _make_wechat_post('wx:a2', handle='acct_alpha', display_name='阿尔法号', published_at=NOW_14 - timedelta(minutes=20))
    wx_b1 = _make_wechat_post('wx:b1', handle='acct_beta', display_name='贝塔号', published_at=NOW_14 - timedelta(minutes=30))
    brief_pick = _make_long_news('cna-world:brief-pick', source_id='cna-world', published_at=NOW_14 - timedelta(hours=5))
    round_pick = _make_long_news('bbc-world:round-pick', source_id='bbc-world', published_at=NOW_14 - timedelta(hours=6))
    too_short = _make_long_news('cna-world:short', num_paras=2, para_len=100)
    too_long = _make_long_news('cna-world:huge', num_paras=30, para_len=350)
    stale_old = _make_long_news('cna-world:old', published_at=NOW_14 - timedelta(hours=30))
    video_yt = _make_wechat_post('yt:vid-1', handle='yt_ch', display_name='YT', extra={'blogger': {'platform': 'youtube', 'handle': 'yt_ch'}})
    preview_post = _make_wechat_post('wx:prev', handle='acct_prev', display_name='预览号', extra={'subscription_preview': True})

    all_items = [wx_a1, wx_a2, wx_b1, brief_pick, round_pick, too_short, too_long, stale_old, video_yt, preview_post]
    ranked = select_candidates(
        all_items,
        now=NOW_14,
        priority_ids={'cna-world:brief-pick', 'bbc-world:round-pick'},
    )
    ranked_ids = [c['item_id'] for c in ranked]
    # Priority brief & round items come FIRST; wx_a1 and wx_b1 are DISTINCT sources; wx_a2 dropped by per-account 1/day cap
    assert ranked_ids[:2] == ['cna-world:brief-pick', 'bbc-world:round-pick']
    assert 'wx:a1' in ranked_ids and 'wx:b1' in ranked_ids
    assert 'wx:a2' not in ranked_ids
    assert source_quota_key(wx_a1) == 'post:wechat:acct_alpha'
    assert source_quota_key(wx_b1) == 'post:wechat:acct_beta'
    for excluded_id in ('cna-world:short', 'cna-world:huge', 'cna-world:old', 'yt:vid-1', 'wx:prev'):
        assert excluded_id not in ranked_ids

    # Off-schedule hour (e.g. 03:05 CST) is skipped with 0 requests
    _write_site_data_fixture(site_data, [wx_a1])
    called = []
    off = run_longform_points(
        site_data_dir=site_data,
        archive_dir=archive_dir,
        preflight_log_paths=[],
        now=datetime(2026, 12, 26, 3, 5, 0, tzinfo=BEIJING),
        caller=lambda payload: (called.append(1) or '{}', {}),
    )
    assert off['status'] == 'skipped'
    assert off['reason'] == 'outside_schedule_hour'
    assert called == []


# ---------------------------------------------------------------------------
# 8. Builder re-verification, corrupt archives, body revision drop & news-sync --dry-run
# ---------------------------------------------------------------------------

def test_8_builder_reverifies_drops_corrupt_and_revised_and_passes_news_sync_dry_run(tmp_path, monkeypatch):
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='test-skip'))

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    lp_archive = tmp_path / 'lp-archive'
    items_dir = archive_items_dir(lp_archive)
    items_dir.mkdir(parents=True)

    good_item = _make_long_news('cna-world:good-1', source_id='cna-world', channel='current')
    revised_item = _make_long_news('cna-world:revised-2', source_id='cna-world', channel='current', title='正文修订测试长文标题')
    spoofed_item = _make_long_news('cna-world:spoof-3', source_id='cna-world', channel='current', title='伪造哈希校验测试长文标题')
    plain_news = make_news_item('cna-world', 'current', 99)

    (in_dir / 'ingest.json').write_text(
        json.dumps(envelope([good_item, revised_item, spoofed_item, plain_news]), ensure_ascii=False),
        encoding='utf-8',
    )

    # 1. Valid archived record for good_item
    good_pts, _ = verify_points_against_item(json.loads(_valid_model_reply_for_item(good_item))['points'], good_item)
    save_archive_record(
        lp_archive,
        item_id=good_item['id'],
        content_hash=compute_content_hash(good_item),
        points=good_pts,
        now=NOW_14,
    )

    # 2. Stale record for revised_item (archived against older body -> hash & quote mismatch)
    old_revised = json.loads(json.dumps(revised_item))
    old_revised['blocks'][3]['text'] = '旧版正文已经发生修订变化，与当前公开版本内容完全不同，且包含旧数据 111%。'
    save_archive_record(
        lp_archive,
        item_id=revised_item['id'],
        content_hash=compute_content_hash(old_revised),
        points=good_pts,
        now=NOW_14,
    )

    # 3. Spoofed-hash record for spoofed_item (matching content_hash, but fabricated number inside point!)
    spoof_slots = extract_slots(spoofed_item['blocks'])
    spoof_allowed = sorted(allowed_slot_indices(spoofed_item['blocks'], title=spoofed_item['title']))
    save_archive_record(
        lp_archive,
        item_id=spoofed_item['id'],
        content_hash=compute_content_hash(spoofed_item),
        points=[
            {'slot_idx': spoof_allowed[0], 'quote': spoof_slots[spoof_allowed[0]][2:22], 'point': '编造数字 99999% 暴涨。', 'ai_summary': True},
            {'slot_idx': spoof_allowed[1], 'quote': spoof_slots[spoof_allowed[1]][2:22], 'point': '编造厂商 FakeCorp 发布。', 'ai_summary': True},
        ],
        now=NOW_14,
    )

    # 4. Corrupt / truncated / non-UTF-8 / forbidden-key schema / expired (>7d) archive files
    (items_dir / 'aaaaaaaaaaaaaaaaaaaaaaaa.json').write_text('{"schema": "rebang.longform-points-record/1", "points": [', encoding='utf-8')
    (items_dir / 'bbbbbbbbbbbbbbbbbbbbbbbb.json').write_bytes(b'\xff\xfe\x80\x00not-utf8')
    (items_dir / 'cccccccccccccccccccccccc.json').write_text(
        json.dumps({'schema': 'bad/1', 'source': 'mail', 'scope': 'private', 'html': '<script>x</script>'}),
        encoding='utf-8',
    )
    expired_path = items_dir / 'dddddddddddddddddddddddd.json'
    expired_path.write_text(
        json.dumps({
            'schema': ARCHIVE_RECORD_SCHEMA,
            'item_id': good_item['id'],
            'content_hash': compute_content_hash(good_item),
            'date': '2026-12-10',
            'generated_at': '2026-12-10T14:00:00+08:00',
            'ai_summary': True,
            'points': good_pts,
        }, ensure_ascii=False),
        encoding='utf-8',
    )

    out_site = tmp_path / 'site-v11'
    report = site_builder.build(
        out_site,
        in_dir,
        now=NOW_14,
        hot_archive_dir=tmp_path / 'hot-arch',
        brief_archive_dir=tmp_path / 'brief-arch',
        longform_points_archive_dir=lp_archive,
    )
    assert report['longform_points']['published'] == 1
    assert report['longform_points']['dropped_corrupt'] == 3
    assert report['longform_points']['dropped_stale'] >= 2  # revised + expired
    assert report['longform_points']['dropped_invalid'] == 1  # spoofed hash

    lp_json = json.loads((out_site / 'data' / 'longform-points.json').read_text(encoding='utf-8'))
    meta_json = json.loads((out_site / 'data' / 'meta.json').read_text(encoding='utf-8'))
    assert lp_json['schema'] == SITE_DATA_SCHEMA
    assert list(lp_json['items'].keys()) == ['cna-world:good-1']
    assert meta_json['longform_point_ids'] == ['cna-world:good-1']

    # Verify ZERO forbidden keys exist anywhere in longform-points.json
    def _walk_keys(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                assert k not in FORBIDDEN_OUTPUT_KEYS, f'forbidden key {k!r} in longform-points.json'
                _walk_keys(v)
        elif isinstance(obj, list):
            for x in obj:
                _walk_keys(x)
    _walk_keys(lp_json)

    # Verify 7-day archive pruning removes expired record
    removed = prune_archive(lp_archive, today='2026-12-26', keep_days=7)
    assert 'dddddddddddddddddddddddd.json' in removed
    assert not expired_path.exists()

    # Full isolated deploy/news-sync.sh --dry-run passes 100% with longform-points.json mounted!
    sync_root = tmp_path / 'sync-sandbox'
    target = sync_root / 'live'
    candidate = sync_root / 'candidate'
    stamp = datetime.now(timezone.utc)
    day = stamp.astimezone(BEIJING).date().isoformat()
    for tree in (target, candidate):
        (tree / 'archive/data').mkdir(parents=True)
        (tree / 'data').mkdir()
        (tree / 'index.html').write_text('<body data-bookmark-scope="public">site</body>', encoding='utf-8')
        saved = html.escape(json.dumps({'id': 'existing-news', 'source': 'World'}), quote=True)
        records = [{
            'uid': 'existing-news',
            'source': 'world',
            'day': day,
            'html': f'<article data-source="world"><a href="../../world/index.html">Story</a>'
                    f'<button data-bookmark="{saved}">Save</button></article>',
        }]
        payload = json.dumps({'schema': 3, 'scope': 'public', 'day': day, 'items': records}).encode('utf-8')
        (tree / f'archive/data/{day}.json').write_bytes(payload)
        (tree / 'archive/manifest.json').write_text(
            json.dumps({'schema': 3, 'scope': 'public', 'days': {day: {'version': hashlib.sha256(payload).hexdigest()}}}),
            encoding='utf-8',
        )
        markup = ''.join(r['html'].replace('../../world/', '../world/') for r in records)
        (tree / f'archive/{day}.html').write_text(
            f'<body data-bookmark-scope="public"><div id="news-fallback">{markup}</div></body>',
            encoding='utf-8',
        )
        (tree / 'data/live.json').write_text(
            json.dumps({'updated': stamp.isoformat(), 'sample': False,
                        'messages': [{'id': 'existing-news', 'source': 'world'}]}),
            encoding='utf-8',
        )
        for idx in range(95):
            (tree / f'asset-{idx}.css').write_text('/* asset */', encoding='utf-8')

    shutil.copytree(out_site, candidate / 'rebang')
    assert (candidate / 'rebang' / 'data' / 'longform-points.json').is_file()
    env = {'PATH': os.environ['PATH'], 'HOME': str(sync_root), 'TMPDIR': str(sync_root)}
    proc = subprocess.run(
        ['bash', str(NEWS_SYNC_SCRIPT), '--source', str(candidate), '--target', str(target),
         '--dry-run', '--work-dir', str(sync_root)],
        text=True,
        capture_output=True,
        timeout=30,
        cwd=sync_root,
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert 'validation=passed' in proc.stdout
    assert 'dry_run=true target_unchanged=true' in proc.stdout


# ---------------------------------------------------------------------------
# 9. Builder exposes 3-day zero-output alert in health.json & degrades on error
# ---------------------------------------------------------------------------

def test_9_builder_exposes_health_alert_and_degrades_cleanly_on_unexpected_error(tmp_path, monkeypatch):
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='test-skip'))

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(
        json.dumps(envelope([make_news_item('cna-world', 'current', 1)]), ensure_ascii=False),
        encoding='utf-8',
    )

    lp_dir = tmp_path / 'lp-alert'
    lp_dir.mkdir()
    (lp_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    empty_site = tmp_path / 'empty' / 'data'
    empty_site.mkdir(parents=True)
    for offset in (2, 1, 0):
        run_longform_points(site_data_dir=empty_site, archive_dir=lp_dir, preflight_log_paths=[], now=NOW_14 - timedelta(days=offset))

    out_site = tmp_path / 'site-health'
    site_builder.build(
        out_site,
        in_dir,
        now=NOW_14,
        hot_archive_dir=tmp_path / 'hot-h',
        brief_archive_dir=tmp_path / 'brief-h',
        longform_points_archive_dir=lp_dir,
    )
    health = json.loads((out_site / 'data' / 'health.json').read_text(encoding='utf-8'))
    assert health['longform_points']['enabled'] is True
    assert health['longform_points']['zero_output_streak_days'] == 3
    assert health['longform_points']['zero_output_3d_alert'] is True
    assert health['longform_points']['status'] == 'alert'

    # Simulate unexpected exception inside write_longform_points_site_data -> build MUST still succeed
    import rebang.longform_points as lp_pkg
    monkeypatch.setattr(lp_pkg, 'write_longform_points_site_data', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('boom')))
    out_degraded = tmp_path / 'site-degraded'
    rep = site_builder.build(
        out_degraded,
        in_dir,
        now=NOW_14,
        hot_archive_dir=tmp_path / 'hot-d',
        brief_archive_dir=tmp_path / 'brief-d',
        longform_points_archive_dir=lp_dir,
    )
    assert rep['longform_points']['error'] == 'RuntimeError'
    lp_fallback = json.loads((out_degraded / 'data' / 'longform-points.json').read_text(encoding='utf-8'))
    assert lp_fallback['schema'] == SITE_DATA_SCHEMA
    assert lp_fallback['items'] == {}
    meta_fallback = json.loads((out_degraded / 'data' / 'meta.json').read_text(encoding='utf-8'))
    assert meta_fallback['longform_point_ids'] == []


# ---------------------------------------------------------------------------
# 10. CLI entrypoint (`python3 -m rebang.longform_points`)
# ---------------------------------------------------------------------------

def test_10_cli_entrypoint_exits_0_disabled_and_dry_run_sample(tmp_path):
    site_data = tmp_path / 'site' / 'data'
    item = _make_long_news('cna-world:cli-1')
    _write_site_data_fixture(site_data, [item])
    arch_dir = tmp_path / 'cli-arch'
    env = dict(os.environ, PYTHONPATH=str(ROOT))

    p_off = subprocess.run(
        [sys.executable, '-m', 'rebang.longform_points', '--site-data', str(site_data),
         '--archive-dir', str(arch_dir), '--now', NOW_14.isoformat()],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=15,
    )
    assert p_off.returncode == 0, p_off.stderr
    assert json.loads(p_off.stdout)['reason'] == 'disabled'
    assert not arch_dir.exists()

    p_dry = subprocess.run(
        [sys.executable, '-m', 'rebang.longform_points', '--site-data', str(site_data),
         '--archive-dir', str(arch_dir), '--dry-run-sample', '--now', NOW_14.isoformat()],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=15,
    )
    assert p_dry.returncode == 0, p_dry.stderr
    payload = json.loads(p_dry.stdout)
    assert payload['status'] == 'dry_run'
    assert payload['candidates_preview'][0]['item_id'] == 'cna-world:cli-1'


# ---------------------------------------------------------------------------
# 11. R1 B1 regression: Chinese numerals, unit swaps, Unicode minus, digit gluing & builder re-verify
# ---------------------------------------------------------------------------

def test_11_b1_chinese_numerals_units_unicode_minus_digit_gluing_and_builder_reverify(tmp_path, monkeypatch):
    slots = [
        '这是一段用于验证中文数量词、单位绑定、负号与相邻数字边界的原文段落：公司本季营收 15 亿元，裁员 200 人，共设 10 20 两组测试，数据中心算力密度提高 45%。',
        '另一段原文用于验证正例：某企业表示效率提升三百倍，市场份额达到九成，营收规模达 15亿元。',
    ]
    allowed = frozenset({0, 1})
    q0 = '公司本季营收 15 亿元，裁员 200 人'
    q1 = '某企业表示效率提升三百倍，市场份额达到九成'

    # 5 bypass classes MUST all be rejected
    bypass_cases = [
        ('cjk_mult_frac', {'slot_idx': 0, 'quote': q0, 'point': '公司新架构吞吐量暴涨三百倍，单次成本下降九成。'}),
        ('cjk_two_wan', {'slot_idx': 0, 'quote': q0, 'point': '公司宣布全球裁员两万人，引发市场关注。'}),
        ('cjk_two_qian', {'slot_idx': 0, 'quote': q0, 'point': '该公司计划在年内裁员两千人以压缩成本。'}),
        ('unit_swap_yi_to_wan', {'slot_idx': 0, 'quote': q0, 'point': '公司本季营收达到 15万元，低于行业预期。'}),
        ('unit_drop_yi', {'slot_idx': 0, 'quote': q0, 'point': '公司本季营收达到 15 元，规模出现异常。'}),
        ('unicode_minus_u2212', {'slot_idx': 0, 'quote': q0, 'point': '数据中心算力密度同比变动 \u221245%，显著回落。'}),
        ('unicode_minus_fullwidth', {'slot_idx': 0, 'quote': q0, 'point': '数据中心算力密度同比变动 \uff0d45%，显著回落。'}),
        ('unicode_minus_endash', {'slot_idx': 0, 'quote': q0, 'point': '数据中心算力密度同比变动 \u201345%，显著回落。'}),
        ('adjacent_digit_glue', {'slot_idx': 0, 'quote': q0, 'point': '本次实验一共部署了 1020台 服务器参与测试。'}),
    ]
    for label, cand in bypass_cases:
        cleaned, reason = verify_point(cand, slots, allowed)
        assert cleaned is None, f'B1 bypass {label} must be rejected, got {cleaned!r}'
        assert reason == 'point_ungrounded_token', (label, reason)

    # Positive anti-false-positive cases: common non-quantity words & verbatim 15亿元 / 三百倍 / 九成 MUST pass
    positive_cases = [
        ('common_words_and_15yi', {
            'slot_idx': 0,
            'quote': q0,
            'point': '这是一家进一步统一第一批一个重点项目的企业，本季营收 15亿元。',
        }),
        ('verbatim_cjk_numerals', {
            'slot_idx': 1,
            'quote': q1,
            'point': '该企业效率提升三百倍，份额达九成，营收为 15亿元。',
        }),
    ]
    for label, cand in positive_cases:
        cleaned, reason = verify_point(cand, slots, allowed)
        assert cleaned is not None, f'B1 positive {label} must be accepted, rejected with {reason!r}'

    # Builder re-verification MUST drop archived records containing fabricated Chinese numerals even with matching hash
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='test-skip'))
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    cjk_fab_item = _make_long_news('cna-world:b1-builder', source_id='cna-world', channel='current')
    (in_dir / 'ingest.json').write_text(
        json.dumps(envelope([cjk_fab_item]), ensure_ascii=False),
        encoding='utf-8',
    )
    lp_archive = tmp_path / 'lp-b1'
    item_slots = extract_slots(cjk_fab_item['blocks'])
    item_allowed = sorted(allowed_slot_indices(cjk_fab_item['blocks'], title=cjk_fab_item['title']))
    save_archive_record(
        lp_archive,
        item_id=cjk_fab_item['id'],
        content_hash=compute_content_hash(cjk_fab_item),
        points=[
            {
                'slot_idx': item_allowed[0],
                'quote': item_slots[item_allowed[0]][1:21],
                'point': 'OpenAI 新架构吞吐量暴涨三百倍，单次成本下降九成。',
                'ai_summary': True,
            },
            {
                'slot_idx': item_allowed[1],
                'quote': item_slots[item_allowed[1]][4:24],
                'point': 'NVIDIA 宣布裁员两万人，算力密度变动 \u221245%。',
                'ai_summary': True,
            },
        ],
        now=NOW_14,
    )
    out_site = tmp_path / 'site-b1'
    report = site_builder.build(
        out_site,
        in_dir,
        now=NOW_14,
        hot_archive_dir=tmp_path / 'hot-b1',
        brief_archive_dir=tmp_path / 'brief-b1',
        longform_points_archive_dir=lp_archive,
    )
    assert report['longform_points']['published'] == 0
    assert report['longform_points']['dropped_invalid'] == 1
    lp_json = json.loads((out_site / 'data' / 'longform-points.json').read_text(encoding='utf-8'))
    meta_json = json.loads((out_site / 'data' / 'meta.json').read_text(encoding='utf-8'))
    assert lp_json['items'] == {}
    assert meta_json['longform_point_ids'] == []


# ---------------------------------------------------------------------------
# 12. R1 N1 regression: worker SIGALRM self-terminates when parent receives SIGTERM
# ---------------------------------------------------------------------------

def test_12_n1_worker_self_terminates_via_sigalrm_after_parent_sigterm(tmp_path):
    site_data = tmp_path / 'site' / 'data'
    archive_dir = tmp_path / 'archive-n1'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    item = _make_long_news('cna-world:n1-orphan')
    _write_site_data_fixture(site_data, [item])

    connected = threading.Event()
    disconnected = threading.Event()
    stop_server = threading.Event()

    class TrickleHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get('Content-Length', '0') or 0)
            _ = self.rfile.read(length)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            connected.set()
            try:
                for _ in range(200):
                    if stop_server.is_set():
                        break
                    self.wfile.write(b' ')
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                disconnected.set()

        def log_message(self, format, *args):  # noqa: A002
            return

    server = ThreadingHTTPServer(('127.0.0.1', 0), TrickleHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    parent_code = f'''
from datetime import datetime, timedelta, timezone
from pathlib import Path
from rebang.longform_points import run_longform_points

run_longform_points(
    site_data_dir=Path({str(site_data)!r}),
    archive_dir=Path({str(archive_dir)!r}),
    preflight_log_paths=[],
    env={{
        'REBANG_AI_GATEWAY_URL': 'http://127.0.0.1:{port}',
        'REBANG_AI_GATEWAY_TOKEN': 'test-token-n1',
    }},
    now=datetime(2026, 12, 26, 14, 5, 0, tzinfo=timezone(timedelta(hours=8))),
    wall_timeout=2.0,
    allow_loopback=True,
)
'''
    parent = subprocess.Popen(
        [sys.executable, '-c', parent_code],
        cwd=ROOT,
        env=dict(os.environ, PYTHONPATH=str(ROOT)),
    )
    try:
        assert connected.wait(timeout=10.0), 'worker did not connect to loopback server'
        # Terminate parent externally with SIGTERM -> orphaned worker MUST self-exit via SIGALRM (~2s)
        t_kill = time.monotonic()
        parent.terminate()
        parent.wait(timeout=5.0)
        assert disconnected.wait(timeout=5.0), 'orphaned worker failed to self-terminate via SIGALRM'
        elapsed = time.monotonic() - t_kill
        assert elapsed < 4.5, f'worker lingered {elapsed:.2f}s after parent SIGTERM'
    finally:
        stop_server.set()
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5.0)
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 13. R1 N2 regression: unhashable ledger entry status (`[]`) fails closed cleanly with exit 0
# ---------------------------------------------------------------------------

def test_13_n2_unhashable_ledger_status_converts_to_ledger_corrupted_and_exits_0(tmp_path):
    site_data = tmp_path / 'site' / 'data'
    item = _make_long_news('cna-world:n2-1')
    _write_site_data_fixture(site_data, [item])

    archive_dir = tmp_path / 'archive-n2'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    bad_ledger = {
        'schema': 'rebang.longform-points-ledger/1',
        'entries': [{
            'run_id': 'r1',
            'date': '2026-12-26',
            'hour': 14,
            'item_id': 'cna-world:n2-1',
            'source_key': 'news:cna-world',
            'status': [],  # unhashable list must NOT raise TypeError!
            'estimated_tokens': 3000,
            'total_tokens': 3000,
        }],
    }
    ledger_path = archive_dir / LEDGER_FILENAME
    raw_bytes = json.dumps(bad_ledger).encode('utf-8')
    ledger_path.write_bytes(raw_bytes)

    log_path = tmp_path / 'n2-runs.jsonl'
    proc = subprocess.run(
        [
            sys.executable, '-m', 'rebang.longform_points',
            '--site-data', str(site_data),
            '--archive-dir', str(archive_dir),
            '--log', str(log_path),
            '--logs-dir', str(tmp_path / 'no-logs'),
            '--now', NOW_14.isoformat(),
        ],
        cwd=ROOT,
        env=dict(os.environ, PYTHONPATH=str(ROOT)),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)
    assert res['status'] == 'error'
    assert res['reason'] == 'ledger_corrupted:ledger_entry_invalid_fields'
    assert ledger_path.read_bytes() == raw_bytes
    logged = [json.loads(line) for line in log_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(logged) == 1
    assert logged[0]['reason'] == 'ledger_corrupted:ledger_entry_invalid_fields'


# ---------------------------------------------------------------------------
# 14. R2 B1-R2 + O1 regression: single magnitude char, 余/多 unit, U+2010/U+2011/负, E2E & builder
# ---------------------------------------------------------------------------

def test_14_b1r2_and_o1_single_magnitude_yu_duo_unicode_hyphen_and_e2e_builder(tmp_path, monkeypatch):
    slots = [
        '这是一段常规测试正文：公司本季营收 15 亿元，计划裁员 200 人，数据中心算力密度提高 45%，并与千问、百度等平台推进合作。',
        '另一段原文用于验证原样引用放行：新方案吞吐量暴涨百倍，生态覆盖上万家机构、200多万用户与200余万人次，数以万计开发者接入，同比波动 \u201045%、\u201145% 与 负45%。',
        '第三段原文验证防止截断：该系统性能较旧版提升三百倍，月活用户达到 200多万人。',
    ]
    allowed = frozenset({0, 1, 2})
    q0 = '计划裁员 200 人，数据中心算力密度提高 45%'
    q1 = '新方案吞吐量暴涨百倍，生态覆盖上万家机构'
    q2 = '该系统性能较旧版提升三百倍，月活用户达到 200多万人'

    # B1-R2 + O1 fabricated single-magnitude / 余多 / Unicode hyphen / 负 MUST all be rejected
    reject_cases = [
        ('bai_bei', {'slot_idx': 0, 'quote': q0, 'point': '公司新架构吞吐量暴涨百倍，引发行业热议。'}),
        ('qian_bei', {'slot_idx': 0, 'quote': q0, 'point': '公司新架构吞吐量暴涨千倍，大幅领先同行。'}),
        ('wan_bei', {'slot_idx': 0, 'quote': q0, 'point': '公司新架构吞吐量暴涨万倍，刷新纪录。'}),
        ('jin_bai_bei', {'slot_idx': 0, 'quote': q0, 'point': '公司新架构吞吐量提升近百倍，远超预期。'}),
        ('shang_wan', {'slot_idx': 0, 'quote': q0, 'point': '该公司宣布全球裁员上万人以缩减开支。'}),
        ('ji_bai', {'slot_idx': 0, 'quote': q0, 'point': '该公司计划在多地裁员几百人优化成本。'}),
        ('jin_qian', {'slot_idx': 0, 'quote': q0, 'point': '该公司计划在本季度裁员近千人。'}),
        ('shu_yi_wan_ji', {'slot_idx': 0, 'quote': q0, 'point': '此次调整波及数以万计员工与合作方。'}),
        ('yu_bai_wan', {'slot_idx': 0, 'quote': q0, 'point': '该平台新增活跃用户逾百万，增长迅速。'}),
        ('chao_shi_yi', {'slot_idx': 0, 'quote': q0, 'point': '该项目累计投入超十亿，周期拉长。'}),
        ('200_yu_wan', {'slot_idx': 0, 'quote': q0, 'point': '公司宣布裁员 200余万人，影响波及全球。'}),
        ('200_duo_wan', {'slot_idx': 0, 'quote': q0, 'point': '公司宣布裁员 200多万人，规模创下新高。'}),
        ('200_space_yu_wan', {'slot_idx': 0, 'quote': q0, 'point': '公司宣布裁员 200 余万人，引发市场震动。'}),
        ('o1_u2010_hyphen', {'slot_idx': 0, 'quote': q0, 'point': '数据中心算力密度同比变动 \u201045%，显著回落。'}),
        ('o1_u2011_nb_hyphen', {'slot_idx': 0, 'quote': q0, 'point': '数据中心算力密度同比变动 \u201145%，显著回落。'}),
        ('o1_cjk_fu', {'slot_idx': 0, 'quote': q0, 'point': '数据中心算力密度同比变动 负45%，显著回落。'}),
        ('o1_cjk_fu_space', {'slot_idx': 0, 'quote': q0, 'point': '数据中心算力密度同比变动 负 45%，显著回落。'}),
        ('drop_duo_wan_unit', {'slot_idx': 2, 'quote': q2, 'point': '该系统月活用户达到 200人，增长平稳。'}),
        ('truncate_sanbaibei', {'slot_idx': 2, 'quote': q2, 'point': '该系统性能较旧版提升百倍，表现亮眼。'}),
    ]
    for label, cand in reject_cases:
        cleaned, reason = verify_point(cand, slots, allowed)
        assert cleaned is None, f'B1-R2/O1 case {label} must be rejected, got {cleaned!r}'
        assert reason == 'point_ungrounded_token', (label, reason)

    # Anti-false-positive common words & verbatim references MUST 100% pass
    accept_cases = [
        ('common_words_and_brands', {
            'slot_idx': 0,
            'quote': q0,
            'point': '一家企业进一步统一第一批一个合作计划，携手千问与百度，本季营收 15亿元。',
        }),
        ('verbatim_baibei_shangwan_200duowan', {
            'slot_idx': 1,
            'quote': q1,
            'point': '新方案吞吐量暴涨百倍，覆盖上万家机构、200多万用户和 200余万人次，数以万计开发者接入。',
        }),
        ('verbatim_o1_hyphens_and_fu', {
            'slot_idx': 1,
            'quote': q1,
            'point': '该指标同比波动 \u201045%、\u201145% 与 负45%，符合预期区间。',
        }),
    ]
    for label, cand in accept_cases:
        cleaned, reason = verify_point(cand, slots, allowed)
        assert cleaned is not None, f'B1-R2/O1 positive {label} must pass, got {reason!r}'

    # End-to-end generator MUST reject fabricated 「暴涨百倍」「裁员上万人」
    site_data = tmp_path / 'site-e2e' / 'data'
    archive_dir = tmp_path / 'arch-e2e'
    archive_dir.mkdir(parents=True)
    (archive_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    e2e_item = _make_long_news('cna-world:b1r2-e2e')
    _write_site_data_fixture(site_data, [e2e_item])
    e2e_slots = extract_slots(e2e_item['blocks'])
    e2e_allowed = sorted(allowed_slot_indices(e2e_item['blocks'], title=e2e_item['title']))
    fabricated_points = [
        {
            'slot_idx': e2e_allowed[0],
            'quote': e2e_slots[e2e_allowed[0]][2:22],
            'point': 'OpenAI 新架构吞吐量暴涨百倍，行业影响深远。',
        },
        {
            'slot_idx': e2e_allowed[1],
            'quote': e2e_slots[e2e_allowed[1]][4:24],
            'point': 'NVIDIA 宣布裁员上万人，算力平台进入量产。',
        },
    ]
    e2e_res = run_longform_points(
        site_data_dir=site_data,
        archive_dir=archive_dir,
        preflight_log_paths=[],
        now=NOW_14,
        caller=lambda payload: (json.dumps({'points': fabricated_points}, ensure_ascii=False), {'total_tokens': 2100}),
    )
    assert e2e_res['status'] == 'skipped'
    assert e2e_res['reason'] == 'verification_rejected'
    assert e2e_res['generated'] == []
    assert not list(archive_items_dir(archive_dir).glob('*.json'))

    # Builder re-verification MUST also drop archived 「暴涨百倍」「裁员上万人」 even with matching content_hash
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='test-skip'))
    in_dir = tmp_path / 'in-b1r2'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(
        json.dumps(envelope([e2e_item]), ensure_ascii=False),
        encoding='utf-8',
    )
    lp_archive = tmp_path / 'lp-b1r2-builder'
    save_archive_record(
        lp_archive,
        item_id=e2e_item['id'],
        content_hash=compute_content_hash(e2e_item),
        points=[dict(p, ai_summary=True) for p in fabricated_points],
        now=NOW_14,
    )
    out_site = tmp_path / 'site-b1r2-builder'
    report = site_builder.build(
        out_site,
        in_dir,
        now=NOW_14,
        hot_archive_dir=tmp_path / 'hot-b1r2',
        brief_archive_dir=tmp_path / 'brief-b1r2',
        longform_points_archive_dir=lp_archive,
    )
    assert report['longform_points']['published'] == 0
    assert report['longform_points']['dropped_invalid'] == 1
    lp_json = json.loads((out_site / 'data' / 'longform-points.json').read_text(encoding='utf-8'))
    meta_json = json.loads((out_site / 'data' / 'meta.json').read_text(encoding='utf-8'))
    assert lp_json['items'] == {}
    assert meta_json['longform_point_ids'] == []


# ---------------------------------------------------------------------------
# 15. R1 N3 regression: ENABLED mtime >= 3 days with zero logs/outputs alerts (no false ok)
# ---------------------------------------------------------------------------

def test_15_n3_enabled_mtime_3days_zero_logs_alerts_and_disabled_stays_ok(tmp_path, monkeypatch):
    # (a) ENABLED absent -> disabled / no alert
    arch_off = tmp_path / 'n3-disabled'
    arch_off.mkdir()
    h_off = compute_zero_output_health(arch_off, now=NOW_14)
    assert h_off['enabled'] is False
    assert h_off['status'] == 'disabled'
    assert h_off['zero_output_3d_alert'] is False
    assert h_off['zero_output_streak_days'] == 0

    # (b) ENABLED present with mtime < 3 days and zero logs -> ok (grace window)
    arch_new = tmp_path / 'n3-new'
    arch_new.mkdir()
    en_new = arch_new / ENABLED_FILENAME
    en_new.write_text('on\n', encoding='utf-8')
    mtime_2d23h = (NOW_14 - timedelta(days=2, hours=23)).timestamp()
    os.utime(en_new, (mtime_2d23h, mtime_2d23h))
    h_new = compute_zero_output_health(arch_new, now=NOW_14)
    assert h_new['enabled'] is True
    assert h_new['status'] == 'ok'
    assert h_new['zero_output_3d_alert'] is False
    assert h_new['zero_output_streak_days'] == 0

    # (c) ENABLED present with mtime >= 3 days and ZERO run logs (startup crash loop) -> alert!
    arch_crash = tmp_path / 'n3-crash'
    arch_crash.mkdir()
    en_crash = arch_crash / ENABLED_FILENAME
    en_crash.write_text('on\n', encoding='utf-8')
    mtime_3d = (NOW_14 - timedelta(days=3)).timestamp()
    os.utime(en_crash, (mtime_3d, mtime_3d))
    h_crash = compute_zero_output_health(arch_crash, now=NOW_14)
    assert h_crash['enabled'] is True
    assert h_crash['status'] == 'alert'
    assert h_crash['zero_output_3d_alert'] is True
    assert h_crash['zero_output_streak_days'] == 3

    # Verify site builder health.json surfaces this silent-crash alert too
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='test-skip'))
    in_dir = tmp_path / 'in-n3'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(
        json.dumps(envelope([make_news_item('cna-world', 'current', 1)]), ensure_ascii=False),
        encoding='utf-8',
    )
    out_site = tmp_path / 'site-n3'
    site_builder.build(
        out_site,
        in_dir,
        now=NOW_14,
        hot_archive_dir=tmp_path / 'hot-n3',
        brief_archive_dir=tmp_path / 'brief-n3',
        longform_points_archive_dir=arch_crash,
    )
    site_health = json.loads((out_site / 'data' / 'health.json').read_text(encoding='utf-8'))
    assert site_health['longform_points']['status'] == 'alert'
    assert site_health['longform_points']['zero_output_3d_alert'] is True
    assert site_health['longform_points']['zero_output_streak_days'] == 3

    # (d) ENABLED present for 5 days: output 2 days ago -> ok; output 3 days ago -> alert
    arch_recent = tmp_path / 'n3-recent-ok'
    arch_recent.mkdir()
    en_recent = arch_recent / ENABLED_FILENAME
    en_recent.write_text('on\n', encoding='utf-8')
    mtime_5d = (NOW_14 - timedelta(days=5)).timestamp()
    os.utime(en_recent, (mtime_5d, mtime_5d))
    (arch_recent / 'runs.jsonl').write_text(
        json.dumps({'date': (NOW_14 - timedelta(days=2)).date().isoformat(), 'status': 'ok', 'points_count': 2}) + '\n',
        encoding='utf-8',
    )
    h_recent = compute_zero_output_health(arch_recent, now=NOW_14)
    assert h_recent['status'] == 'ok'
    assert h_recent['zero_output_3d_alert'] is False

    arch_stale = tmp_path / 'n3-stale-alert'
    arch_stale.mkdir()
    en_stale = arch_stale / ENABLED_FILENAME
    en_stale.write_text('on\n', encoding='utf-8')
    os.utime(en_stale, (mtime_5d, mtime_5d))
    (arch_stale / 'runs.jsonl').write_text(
        json.dumps({'date': (NOW_14 - timedelta(days=3)).date().isoformat(), 'status': 'ok', 'points_count': 2}) + '\n',
        encoding='utf-8',
    )
    h_stale = compute_zero_output_health(arch_stale, now=NOW_14)
    assert h_stale['status'] == 'alert'
    assert h_stale['zero_output_3d_alert'] is True
    assert h_stale['zero_output_streak_days'] == 3


# ---------------------------------------------------------------------------
# 16. R1 N4 regression: --manual-sample-dir defaults log inside sample dir (never prod log)
# ---------------------------------------------------------------------------

def test_16_n4_manual_sample_dir_defaults_log_inside_sample_dir_never_prod(tmp_path, monkeypatch, capsys):
    import rebang.longform_points.__main__ as cli_mod

    site_data = tmp_path / 'site-n4' / 'data'
    item = _make_long_news('cna-world:n4-cli-1')
    _write_site_data_fixture(site_data, [item])
    fake_prod_log = tmp_path / 'prod-logs' / 'longform-points.jsonl'
    monkeypatch.setattr(cli_mod, 'DEFAULT_LOG_PATH', fake_prod_log)

    sample_dir = tmp_path / 'manual-sample-n4'
    rc = cli_mod.main([
        '--site-data', str(site_data),
        '--archive-dir', str(tmp_path / 'prod-arch-unused'),
        '--logs-dir', str(tmp_path / 'empty-logs'),
        '--gateway-env-file', str(tmp_path / 'missing-gw.env'),
        '--manual-sample-dir', str(sample_dir),
        '--now', NOW_14.isoformat(),
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out['mode'] == 'manual_sample'
    assert out['reason'] == 'gateway_not_configured'
    assert not fake_prod_log.exists(), 'manual-sample-dir must NEVER write production log'
    sample_log = sample_dir / 'longform-points.jsonl'
    assert sample_log.is_file(), 'expected default log inside manual-sample-dir'
    records = [json.loads(line) for line in sample_log.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(records) == 1
    assert records[0]['mode'] == 'manual_sample'
    assert not (sample_dir / ENABLED_FILENAME).exists()

    # Explicit --log still overrides even with --manual-sample-dir
    sample_dir_2 = tmp_path / 'manual-sample-n4-explicit'
    explicit_log = tmp_path / 'custom-manual.jsonl'
    rc2 = cli_mod.main([
        '--site-data', str(site_data),
        '--archive-dir', str(tmp_path / 'prod-arch-unused'),
        '--logs-dir', str(tmp_path / 'empty-logs'),
        '--gateway-env-file', str(tmp_path / 'missing-gw.env'),
        '--manual-sample-dir', str(sample_dir_2),
        '--log', str(explicit_log),
        '--now', NOW_14.isoformat(),
    ])
    assert rc2 == 0
    _ = capsys.readouterr()
    assert explicit_log.is_file()
    assert not (sample_dir_2 / 'longform-points.jsonl').exists()
    assert not fake_prod_log.exists()

    # Subprocess CLI verification: production var/rebang/logs/longform-points.jsonl stays untouched
    prod_repo_log = ROOT / 'var' / 'rebang' / 'logs' / 'longform-points.jsonl'
    existed_before = prod_repo_log.exists()
    mtime_before = prod_repo_log.stat().st_mtime_ns if existed_before else None
    sub_sample = tmp_path / 'manual-sample-n4-sub'
    proc = subprocess.run(
        [
            sys.executable, '-m', 'rebang.longform_points',
            '--site-data', str(site_data),
            '--archive-dir', str(tmp_path / 'prod-arch-unused'),
            '--logs-dir', str(tmp_path / 'empty-logs'),
            '--gateway-env-file', str(tmp_path / 'missing-gw.env'),
            '--manual-sample-dir', str(sub_sample),
            '--now', NOW_14.isoformat(),
        ],
        cwd=ROOT,
        env=dict(os.environ, PYTHONPATH=str(ROOT)),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert (sub_sample / 'longform-points.jsonl').is_file()
    assert prod_repo_log.exists() == existed_before
    if existed_before:
        assert prod_repo_log.stat().st_mtime_ns == mtime_before


# ---------------------------------------------------------------------------
# 17. PR #291 R1 B1-FP regression: prefix brand/common words, 11-19 CJK teens, 成百上千 (unit + E2E)
# ---------------------------------------------------------------------------

def test_17_b1fp_prefix_brands_teens_chengbaishangqian_unit_and_e2e(tmp_path, monkeypatch):
    slots = [
        '业内报道称，用户能在千问直接下单并调用工具，企业也能在百度云接入模型，平台倡导万物互联与百姓普惠服务。',
        '财报披露，公司累计投入超过十五亿元研发算力，近十五年保持稳健增长，目前已在海外覆盖超过十二家核心机构，吸引成百上千家开发者入驻。',
    ]
    allowed = frozenset({0, 1})
    q0 = '用户能在千问直接下单并调用工具，企业也能在百度云接入模型'
    q1 = '公司累计投入超过十五亿元研发算力，近十五年保持稳健增长'

    # All B1-FP false-positive regression cases MUST pass
    positive_cases = [
        ('tongguo_qianwen', {'slot_idx': 0, 'quote': q0, 'point': '用户可以通过千问直接下单并调用各类服务工具。'}),
        ('tongguo_baidu', {'slot_idx': 0, 'quote': q0, 'point': '企业也可以通过百度云快速接入该大模型服务。'}),
        ('yi_qianwen', {'slot_idx': 0, 'quote': q0, 'point': '该生态以千问为底座，支持用户直接完成下单操作。'}),
        ('yi_wanwu', {'slot_idx': 0, 'quote': q0, 'point': '平台坚持以万物互联为方向拓展企业级应用场景。'}),
        ('yi_baixing', {'slot_idx': 0, 'quote': q0, 'point': '该方案强调以百姓为本，提升普惠服务的覆盖面。'}),
        ('chaoguo_shiwuyi', {'slot_idx': 1, 'quote': q1, 'point': '财报显示公司累计投入超过十五亿元用于算力研发。'}),
        ('jin_shiwunian', {'slot_idx': 1, 'quote': q1, 'point': '该企业在近十五年内持续保持稳健的业务增长。'}),
        ('chaoguo_shierjia', {'slot_idx': 1, 'quote': q1, 'point': '目前该平台已在海外市场覆盖超过十二家核心机构。'}),
        ('chengbaishangqian', {'slot_idx': 1, 'quote': q1, 'point': '生态体系已吸引成百上千家开发者入驻参与建设。'}),
    ]
    for label, cand in positive_cases:
        cleaned, reason = verify_point(cand, slots, allowed)
        assert cleaned is not None, f'B1-FP positive {label} must pass, got {reason!r}'

    # Guardrail checks: 「上百度电」 and fabricated teens MUST still be rejected
    negative_cases = [
        ('shang_baidu_dian', {'slot_idx': 0, 'quote': q0, 'point': '单次推理耗电高达上百度电，超出机房负载预期。'}),
        ('fabricated_shiwuyi', {'slot_idx': 0, 'quote': q0, 'point': '企业通过百度云投入超过十五亿元建设新集群。'}),
        ('fabricated_shierjia', {'slot_idx': 0, 'quote': q0, 'point': '该平台通过千问合作覆盖超过十二家海外机构。'}),
    ]
    for label, cand in negative_cases:
        cleaned, reason = verify_point(cand, slots, allowed)
        assert cleaned is None, f'B1-FP negative {label} must be rejected, got {cleaned!r}'
        assert reason == 'point_ungrounded_token', (label, reason)

    # End-to-end generator + builder re-verification for both B1-FP E2E reproduction cases
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='test-skip'))

    filler = '业内分析人士持续追踪相关产业链演进，关注模型稳定性、可审计性与可验证性等工程指标。'
    pad = filler * 10

    def _make_b1fp_item(item_id: str, title: str, slot_a: str, slot_b: str) -> dict:
        blocks = [
            {'type': 'h', 'text': title},
            {'type': 'p', 'text': f'{slot_a}{pad}'},
            {'type': 'p', 'text': f'{slot_b}{pad}'},
            {'type': 'p', 'text': f'补充背景观察一：{pad}'},
            {'type': 'p', 'text': f'补充背景观察二：{pad}'},
            {'type': 'p', 'text': f'补充背景观察三：{pad}'},
            {'type': 'p', 'text': f'补充背景观察四：{pad}'},
        ]
        body = '\n\n'.join(b['text'] for b in blocks)
        return {
            'id': item_id,
            'kind': 'news',
            'source_id': 'cna-world',
            'source_name': '来源-cna-world',
            'channel': 'current',
            'title': title,
            'summary': '深度观察长文摘要。',
            'body': body,
            'blocks': blocks,
            'url': f'https://example.test/news/{item_id.replace(":", "-")}',
            'published_at': (NOW_14 - timedelta(hours=2)).isoformat(),
            'fetched_at': (NOW_14 - timedelta(hours=2)).isoformat(),
            'lang': 'zh',
            'chinese_release': True,
            'published_at_verified': True,
            'web_body_source': 'article',
        }

    item_teens = _make_b1fp_item(
        'cna-world:b1fp-teens',
        '企业算力研发长期投入与海外生态扩展报告',
        '公司累计投入超过十五亿元研发新一代算力底座，近十五年保持稳健增速。',
        '该平台已覆盖超过十二家海外核心机构，吸引成百上千家生态伙伴接入。',
    )
    item_brands = _make_b1fp_item(
        'bbc-world:b1fp-brands',
        '大模型生态平台千问与百度云企业应用观察',
        '最新调查显示，用户能在千问直接下单并完成复杂服务调用，推动万物互联落地。',
        '同时，企业也能在百度云快速调用多款开源模型，面向百姓提供普惠数字服务。',
    )
    item_brands['source_id'] = 'bbc-world'

    cases = [
        (
            item_teens,
            [
                {'slot_idx': 1, 'quote': '公司累计投入超过十五亿元研发新一代算力底座', 'point': '公司累计投入超过十五亿元研发新一代算力底座，近十五年保持稳健增速。'},
                {'slot_idx': 2, 'quote': '该平台已覆盖超过十二家海外核心机构', 'point': '该平台已覆盖超过十二家海外核心机构，吸引成百上千家生态伙伴接入。'},
            ],
        ),
        (
            item_brands,
            [
                {'slot_idx': 1, 'quote': '用户能在千问直接下单并完成复杂服务调用', 'point': '用户可以通过千问直接下单，以千问为底座推进以万物互联为核心的场景落地。'},
                {'slot_idx': 2, 'quote': '企业也能在百度云快速调用多款开源模型', 'point': '企业可以通过百度云快速调用模型，坚持以百姓为本拓展普惠服务。'},
            ],
        ),
    ]

    for idx, (it, points_reply) in enumerate(cases):
        s_dir = tmp_path / f'site-b1fp-{idx}' / 'data'
        a_dir = tmp_path / f'arch-b1fp-{idx}'
        a_dir.mkdir(parents=True)
        (a_dir / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
        _write_site_data_fixture(s_dir, [it])
        res = run_longform_points(
            site_data_dir=s_dir,
            archive_dir=a_dir,
            preflight_log_paths=[],
            now=NOW_14,
            caller=lambda payload, pts=points_reply: (json.dumps({'points': pts}, ensure_ascii=False), {'total_tokens': 2200}),
        )
        assert res['status'] == 'ok', res
        assert len(res['generated']) == 1

        in_dir = tmp_path / f'in-b1fp-{idx}'
        in_dir.mkdir()
        (in_dir / 'ingest.json').write_text(json.dumps(envelope([it]), ensure_ascii=False), encoding='utf-8')
        out_site = tmp_path / f'out-b1fp-{idx}'
        rep = site_builder.build(
            out_site,
            in_dir,
            now=NOW_14,
            hot_archive_dir=tmp_path / f'hot-b1fp-{idx}',
            brief_archive_dir=tmp_path / f'brief-b1fp-{idx}',
            longform_points_archive_dir=a_dir,
        )
        assert rep['longform_points']['published'] == 1, rep['longform_points']
        lp_json = json.loads((out_site / 'data' / 'longform-points.json').read_text(encoding='utf-8'))
        assert list(lp_json['items'].keys()) == [it['id']]


# ---------------------------------------------------------------------------
# 18. Wave-2B quote length boundaries (8..64) & prompt guidance contract
# ---------------------------------------------------------------------------

def test_18_wave2b_quote_length_boundaries_and_prompt_contract(tmp_path, monkeypatch):
    assert MIN_QUOTE_CHARS == 8
    assert MAX_QUOTE_CHARS == 64
    assert MAX_COMPLETION_TOKENS == 500
    assert ALLOW_DEEPSEEK_FALLBACK is False

    # Prompt guides 12–30 char buffer within 64-char hard cap and forbids cross-slot / title token borrowing
    assert '12–30 字' in SYSTEM_PROMPT
    assert '64 字' in SYSTEM_PROMPT
    assert '8–36' not in SYSTEM_PROMPT
    assert '文章标题' in SYSTEM_PROMPT
    assert '其他段落' in SYSTEM_PROMPT

    # Build a dense Chinese slot (>80 non-whitespace chars) to test exact boundary lengths 7/8/36/48/64/65
    dense_slot = (
        '这是一段用于精确检验长文导读引文字符上限与边界条件的合成中文正文段落，'
        '其中记录了研发团队在二零二六年持续推进系统稳定性、可验证性与工程可靠性建设的关键里程碑结论与公开观察。'
    )
    assert len(strip_ws(dense_slot)) >= 80
    # Also include a whitespace-bearing slot to verify length is counted after strip_ws
    ws_slot = (
        '在2026年12月26日发布的公开技术评测中，'
        'OpenAI 公布了新一代 GPT-5.2 推理架构，'
        '整体吞吐量提升 30.5%，单次调用成本下降 1,200 美元，并同步开源了多组评测基准。'
    )
    slots = [dense_slot, ws_slot]
    allowed = frozenset({0, 1})
    valid_point_0 = '研发团队持续推进系统稳定性、可验证性与工程可靠性建设。'

    for exact_len, should_pass in [
        (7, False),
        (8, True),
        (36, True),
        (48, True),
        (64, True),
        (65, False),
    ]:
        quote = dense_slot[:exact_len]
        assert len(strip_ws(quote)) == exact_len
        cleaned, reason = verify_point({'slot_idx': 0, 'quote': quote, 'point': valid_point_0}, slots, allowed)
        if should_pass:
            assert cleaned is not None, f'quote length {exact_len} must pass, got {reason!r}'
            assert reason is None
            assert cleaned['quote'] == quote
        else:
            assert cleaned is None, f'quote length {exact_len} must be rejected'
            assert reason == 'quote_length_out_of_range'

    # Whitespace-bearing quote: exact 64 non-whitespace chars passes, 65 fails
    def _prefix_with_non_ws_len(text: str, target_len: int) -> str:
        count = 0
        for i, ch in enumerate(text):
            if not ch.isspace():
                count += 1
                if count == target_len:
                    return text[:i + 1]
        raise AssertionError('text too short')

    q_ws_64 = _prefix_with_non_ws_len(ws_slot, 64)
    q_ws_65 = _prefix_with_non_ws_len(ws_slot, 65)
    assert len(q_ws_64) > 64 and len(strip_ws(q_ws_64)) == 64
    assert len(strip_ws(q_ws_65)) == 65
    valid_point_1 = 'OpenAI 公布 GPT-5.2 推理架构，吞吐量提升 30.5%，成本下降 1,200 美元。'
    ok_ws_64, err_ws_64 = verify_point({'slot_idx': 1, 'quote': q_ws_64, 'point': valid_point_1}, slots, allowed)
    assert ok_ws_64 is not None and err_ws_64 is None
    bad_ws_65, err_ws_65 = verify_point({'slot_idx': 1, 'quote': q_ws_65, 'point': valid_point_1}, slots, allowed)
    assert bad_ws_65 is None and err_ws_65 == 'quote_length_out_of_range'

    # Guardrails remain strictly enforced even for valid 48–64 char quotes
    tampered_48 = dense_slot[:47] + '！'
    assert len(strip_ws(tampered_48)) == 48
    c_tamper, r_tamper = verify_point({'slot_idx': 0, 'quote': tampered_48, 'point': valid_point_0}, slots, allowed)
    assert c_tamper is None and r_tamper == 'quote_not_exact_substring'

    c_ungrounded, r_ungrounded = verify_point(
        {'slot_idx': 1, 'quote': q_ws_64, 'point': 'Anthropic 公布新架构，吞吐量提升 99%。'},
        slots,
        allowed,
    )
    assert c_ungrounded is None and r_ungrounded == 'point_ungrounded_token'

    c_html, r_html = verify_point(
        {'slot_idx': 1, 'quote': q_ws_64, 'point': 'OpenAI 发布<b>GPT-5.2</b>提升吞吐量 30.5%。'},
        slots,
        allowed,
    )
    assert c_html is None and r_html == 'point_forbidden_url_or_html'

    # End-to-end generator + builder re-verification accepts 48-char and 64-char quotes, rejects 65-char quotes
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='test-skip'))
    item = _make_long_news('cna-world:quote64-e2e')
    item_slots = extract_slots(item['blocks'])
    item_allowed = sorted(allowed_slot_indices(item['blocks'], title=item['title']))
    s0, s1 = item_allowed[0], item_allowed[1]
    q48 = _prefix_with_non_ws_len(item_slots[s0], 48)
    q64 = _prefix_with_non_ws_len(item_slots[s1], 64)
    q65 = _prefix_with_non_ws_len(item_slots[s0], 65)
    assert len(strip_ws(q48)) == 48 and len(strip_ws(q64)) == 64 and len(strip_ws(q65)) == 65

    # (a) 48 + 64 passes generator & builder re-verify
    site_ok = tmp_path / 'site-q64-ok' / 'data'
    arch_ok = tmp_path / 'arch-q64-ok'
    arch_ok.mkdir(parents=True)
    (arch_ok / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    _write_site_data_fixture(site_ok, [item])
    reply_ok = json.dumps({
        'points': [
            {
                'slot_idx': s0,
                'quote': q48,
                'point': 'OpenAI 公布 GPT-5.2 推理架构，吞吐量提升 30.5%，单次成本下降 1,200 美元。',
            },
            {
                'slot_idx': s1,
                'quote': q64,
                'point': 'NVIDIA 的 Blackwell 平台于 2026-12-20 进入全面量产，算力密度提高 45%。',
            },
        ]
    }, ensure_ascii=False)
    res_ok = run_longform_points(
        site_data_dir=site_ok,
        archive_dir=arch_ok,
        preflight_log_paths=[],
        now=NOW_14,
        caller=lambda payload: (reply_ok, {'total_tokens': 2300}),
    )
    assert res_ok['status'] == 'ok', res_ok

    in_dir = tmp_path / 'in-q64'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(envelope([item]), ensure_ascii=False), encoding='utf-8')
    out_site = tmp_path / 'out-q64'
    rep = site_builder.build(
        out_site,
        in_dir,
        now=NOW_14,
        hot_archive_dir=tmp_path / 'hot-q64',
        brief_archive_dir=tmp_path / 'brief-q64',
        longform_points_archive_dir=arch_ok,
    )
    assert rep['longform_points']['published'] == 1
    lp_json = json.loads((out_site / 'data' / 'longform-points.json').read_text(encoding='utf-8'))
    assert list(lp_json['items'].keys()) == ['cna-world:quote64-e2e']
    assert [len(strip_ws(p['quote'])) for p in lp_json['items']['cna-world:quote64-e2e']['points']] == [48, 64]

    # (b) 65-char quote rejected end-to-end (leaving <2 valid points -> article discarded)
    site_bad = tmp_path / 'site-q65-bad' / 'data'
    arch_bad = tmp_path / 'arch-q65-bad'
    arch_bad.mkdir(parents=True)
    (arch_bad / ENABLED_FILENAME).write_text('on\n', encoding='utf-8')
    _write_site_data_fixture(site_bad, [item])
    reply_bad = json.dumps({
        'points': [
            {
                'slot_idx': s0,
                'quote': q65,
                'point': 'OpenAI 公布 GPT-5.2 推理架构，吞吐量提升 30.5%。',
            },
            {
                'slot_idx': s1,
                'quote': q64,
                'point': 'NVIDIA 的 Blackwell 平台于 2026-12-20 进入全面量产，算力密度提高 45%。',
            },
        ]
    }, ensure_ascii=False)
    res_bad = run_longform_points(
        site_data_dir=site_bad,
        archive_dir=arch_bad,
        preflight_log_paths=[],
        now=NOW_14,
        caller=lambda payload: (reply_bad, {'total_tokens': 2300}),
    )
    assert res_bad['status'] == 'skipped'
    assert res_bad['reason'] == 'verification_rejected'
    assert 'quote_length_out_of_range' in res_bad['reject_reasons']
    assert 'below_min_points' in res_bad['reject_reasons']





