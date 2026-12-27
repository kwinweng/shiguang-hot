"""CLI entrypoint: `python3 -I -B rebang/learn_map/__main__.py` (or `python3 -B -m rebang.learn_map`).

Note: Python `-I` (isolated mode) strips cwd and `PYTHONPATH` from `sys.path`, so isolated
invocations outside an installed wheel must use the script path `rebang/learn_map/__main__.py`.

Pure stdlib fast-path:
- Strictly rejects naive (timezone-less) `--now` with non-zero exit code.
- When `ENABLED` is missing/unbound or `now >= 2027-01-11T00:00:00+08:00` (or `< 2026-12-27`),
  immediately prints `status=skipped` JSON and exits 0 BEFORE importing heavy modules, creating
  directories, reading credentials, or writing logs (0 requests, 0 file writes).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

if __package__ in (None, ''):
    _ROOT = str(Path(__file__).resolve().parents[2])
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

from rebang.learn_map.schema import (
    ALLOW_DEEPSEEK_FALLBACK,
    BEIJING,
    MODEL,
    TRIAL_ID,
    TRIAL_START,
    SafePathError,
    StrictJSONError,
    is_trial_expired,
    parse_aware_iso,
    read_regular_file_nofollow,
    strict_json_loads,
    to_beijing,
)

ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_SITE_DATA_DIR = ROOT / 'site-v11' / 'data'
_DEFAULT_ARCHIVE_DIR = ROOT / 'var' / 'rebang' / 'learn-map'
_DEFAULT_PRIVATE_DIR = ROOT / 'var' / 'rebang' / 'learn-map-private'
_DEFAULT_LOGS_DIR = ROOT / 'var' / 'rebang' / 'logs'
_DEFAULT_LOG_PATH = _DEFAULT_LOGS_DIR / 'learn-map.jsonl'


def _fast_is_enabled(archive_dir: Path) -> bool:
    """Pure stdlib fast check for `<archive_dir>/ENABLED` bound to `TRIAL_ID`."""
    try:
        raw_bytes = read_regular_file_nofollow(archive_dir / 'ENABLED', max_bytes=4096, require_single_link=True)
    except SafePathError:
        return False
    try:
        text = raw_bytes.decode('utf-8').strip()
    except UnicodeDecodeError:
        return False
    if not text:
        return False
    if text == TRIAL_ID:
        return True
    if text.startswith('{'):
        try:
            doc = strict_json_loads(text, max_bytes=4096)
            return isinstance(doc, dict) and doc.get('trial_id') == TRIAL_ID
        except StrictJSONError:
            return False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if line == TRIAL_ID:
            return True
        if '=' in line:
            k, v = line.split('=', 1)
            if k.strip().lower() == 'trial_id' and v.strip() == TRIAL_ID:
                return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='python3 -m rebang.learn_map',
        description='拾光资讯 `#/learn` 离线学习地图生成器（2 周试跑，默认关闭，禁付费回退）。',
    )
    parser.add_argument('--mode', choices=('extract', 'assemble'), default='extract', help='运行模式：extract 或 assemble')
    parser.add_argument('--site-data', default=str(_DEFAULT_SITE_DATA_DIR), help='已发布的 site-v11/data 目录')
    parser.add_argument('--archive-dir', default=str(_DEFAULT_ARCHIVE_DIR), help='公开归档与共享试跑账本目录（含 ENABLED）')
    parser.add_argument('--private-dir', default=str(_DEFAULT_PRIVATE_DIR), help='物理隔离的私有建议目录（0700/0600）')
    parser.add_argument('--log', default=str(_DEFAULT_LOG_PATH), help='结构化运行日志 JSONL 路径')
    parser.add_argument('--logs-dir', default=str(_DEFAULT_LOGS_DIR), help='2h 预检日志目录')
    parser.add_argument('--verified-pages-manifest', default=None, help='已发布 Pages meta.json 或校验清单路径')
    parser.add_argument('--gateway-env-file', default=None, help='网关私有配置文件路径')
    parser.add_argument('--dry-run', action='store_true', help='仅离线选篇预览（0 请求、0 写盘）')
    parser.add_argument('--now', default=None, help='带时区 ISO-8601 时间（拒绝无时区；仅测试配合 --allow-test-clock）')
    parser.add_argument('--allow-test-clock', action='store_true', help='仅在隔离/loopback 测试模式允许 --now 覆盖时钟')
    parser.add_argument('--allow-loopback', action='store_true', help='仅测试允许本地回环假网关')
    parser.add_argument('--wall-timeout', type=float, default=35.0, help='单次请求父进程硬超时秒数（最大 35）')
    parser.add_argument('--code-sha', default='local', help='写入 provenance 的代码提交号')
    args = parser.parse_args(argv)

    # 1. Strictly parse `--now` (reject naive timestamps with non-zero exit code).
    parsed_now: datetime | None = None
    if args.now is not None:
        try:
            parsed_now = to_beijing(parse_aware_iso(args.now))
        except ValueError as exc:
            sys.stderr.write(f'error: invalid --now ({exc}): explicit timezone offset is required\n')
            return 2

    effective_now = parsed_now if parsed_now is not None else datetime.now(timezone.utc).astimezone(BEIJING)
    today = effective_now.date().isoformat()
    archive_dir = Path(args.archive_dir)

    # 2. Pure stdlib fast-path BEFORE importing heavy modules, creating dirs, reading credentials, or logging.
    if is_trial_expired(effective_now):
        print(json.dumps({
            'mode': args.mode,
            'status': 'skipped',
            'reason': 'trial_expired',
            'trial_id': TRIAL_ID,
            'date': today,
            'requests_made': 0,
            'model': MODEL,
            'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
        }, ensure_ascii=False))
        return 0

    if effective_now < TRIAL_START:
        print(json.dumps({
            'mode': args.mode,
            'status': 'skipped',
            'reason': 'before_trial_start',
            'trial_id': TRIAL_ID,
            'date': today,
            'requests_made': 0,
            'model': MODEL,
            'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
        }, ensure_ascii=False))
        return 0

    if not _fast_is_enabled(archive_dir):
        print(json.dumps({
            'mode': args.mode,
            'status': 'skipped',
            'reason': 'disabled',
            'trial_id': TRIAL_ID,
            'date': today,
            'requests_made': 0,
            'model': MODEL,
            'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
        }, ensure_ascii=False))
        return 0

    if parsed_now is not None and not args.allow_test_clock:
        sys.stderr.write('error: --now requires --allow-test-clock in isolated/loopback test mode\n')
        return 2

    # 3. Proceed to full orchestrator only when enabled & within trial window.
    from rebang.learn_map.generate import run_learn_map

    result = run_learn_map(
        mode=args.mode,
        site_data_dir=Path(args.site_data),
        archive_dir=archive_dir,
        private_dir=Path(args.private_dir),
        log_path=Path(args.log),
        logs_dir=Path(args.logs_dir) if args.logs_dir else None,
        verified_pages_manifest=Path(args.verified_pages_manifest) if args.verified_pages_manifest else None,
        gateway_env_path=Path(args.gateway_env_file) if args.gateway_env_file else None,
        now=parsed_now,
        allow_test_clock=bool(args.allow_test_clock),
        allow_loopback=bool(args.allow_loopback),
        dry_run=bool(args.dry_run),
        wall_timeout=float(args.wall_timeout),
        code_sha=str(args.code_sha),
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
