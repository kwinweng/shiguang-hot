"""CLI entrypoint: `python3 -m rebang.longform_points`."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path

from rebang.longform_points.generate import (
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_LOG_PATH,
    DEFAULT_LOGS_DIR,
    DEFAULT_SITE_DATA_DIR,
    DEFAULT_WALL_CLOCK_TIMEOUT_SECONDS,
    MAX_PER_RUN,
    run_longform_points,
)


def _parse_now(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw.replace('Z', '+00:00'))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='python3 -m rebang.longform_points',
        description='拾光资讯 Wave-2B 长文带段号导读旁路生成器（默认关闭，禁付费回退）。',
    )
    parser.add_argument('--site-data', default=str(DEFAULT_SITE_DATA_DIR), help='上一轮已发布的 site-v11/data 目录')
    parser.add_argument('--archive-dir', default=str(DEFAULT_ARCHIVE_DIR), help='旁路归档与账本目录（含 ENABLED 开关）')
    parser.add_argument(
        '--log',
        default=None,
        help='结构化运行日志 JSONL 路径（默认 var/rebang/logs/longform-points.jsonl；--manual-sample-dir 时默认落盘该目录内）',
    )
    parser.add_argument('--logs-dir', default=str(DEFAULT_LOGS_DIR), help='短窗预检日志目录')
    parser.add_argument('--gateway-env-file', default=None, help='网关私有配置文件路径（默认 ~/.config/rebang/ai-gateway.env）')
    parser.add_argument('--dry-run-sample', action='store_true', help='离线预览选篇与 token 估算（零请求、不写线上目录）')
    parser.add_argument('--manual-sample-dir', default=None, help='显式人工抽检输出目录（遵守硬帽、禁付费回退、不创建 ENABLED）')
    parser.add_argument('--limit', type=int, default=MAX_PER_RUN, help='人工抽检模式单次上限（周期模式固定 1）')
    parser.add_argument('--wall-timeout', type=float, default=DEFAULT_WALL_CLOCK_TIMEOUT_SECONDS, help='单次请求硬墙钟上限（秒，最大 30）')
    parser.add_argument('--now', default=None, help='覆盖当前时间（ISO 8601，仅测试用）')
    args = parser.parse_args(argv)

    manual_sample_dir = Path(args.manual_sample_dir) if args.manual_sample_dir else None
    if args.log is not None:
        log_path = Path(args.log) if args.log else None
    elif manual_sample_dir is not None:
        log_path = manual_sample_dir / DEFAULT_LOG_PATH.name
    else:
        log_path = DEFAULT_LOG_PATH

    result = run_longform_points(
        site_data_dir=Path(args.site_data),
        archive_dir=Path(args.archive_dir),
        log_path=log_path,
        logs_dir=Path(args.logs_dir) if args.logs_dir else None,
        gateway_env_path=Path(args.gateway_env_file) if args.gateway_env_file else None,
        now=_parse_now(args.now),
        dry_run_sample=args.dry_run_sample,
        manual_sample_dir=manual_sample_dir,
        limit=args.limit,
        wall_timeout=args.wall_timeout,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
