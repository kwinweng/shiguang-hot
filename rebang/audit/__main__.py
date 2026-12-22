"""CLI 入口：python3 -m rebang.audit --out var/rebang/reports --month YYYY-MM"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .source_value import (
    BEIJING,
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_BLOGGERS_PATH,
    DEFAULT_CHANNELS_PATH,
    DEFAULT_EVENTS_SHADOW_DIR,
    DEFAULT_HEALTH_PATH,
    DEFAULT_OUT_DIR,
    STALE_DAYS_THRESHOLD,
    T3_LOW_OUTPUT_MAX_ITEMS,
    WINDOW_DAYS,
    audit_sources,
    parse_iso_date,
    validate_month,
    write_audit_reports,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python3 -m rebang.audit',
        description='0-Token、零外网、100% 只读月度源价值审计（产出 Markdown 决策卡与 JSON 报告）。',
    )
    parser.add_argument(
        '--out',
        default=str(DEFAULT_OUT_DIR),
        help='输出目录（默认 var/rebang/reports），原子写入 source-audit-YYYY-MM.{md,json}',
    )
    parser.add_argument(
        '--month',
        default=None,
        help='审计月份 YYYY-MM（默认当前北京月份，或 --as-of 所在月份）',
    )
    parser.add_argument(
        '--as-of',
        default=None,
        help='可选统计截止日 YYYY-MM-DD（用于月中或合成测试固定 30 天窗口终点）',
    )
    parser.add_argument(
        '--channels',
        default=str(DEFAULT_CHANNELS_PATH),
        help='只读 channels.json 路径',
    )
    parser.add_argument(
        '--bloggers',
        default=str(DEFAULT_BLOGGERS_PATH),
        help='只读 bloggers.json 路径',
    )
    parser.add_argument(
        '--health',
        default=str(DEFAULT_HEALTH_PATH),
        help='只读公开 health.json 路径（缺省时优雅降级）',
    )
    parser.add_argument(
        '--archive',
        default=str(DEFAULT_ARCHIVE_DIR),
        help='只读归档目录路径（默认 var/rebang/archive，缺省时优雅降级为 0）',
    )
    parser.add_argument(
        '--events-shadow',
        default=str(DEFAULT_EVENTS_SHADOW_DIR),
        help='可选只读事件影子目录路径（默认 var/rebang/events-shadow，缺省时优雅降级为 0）',
    )
    parser.add_argument(
        '--window-days',
        type=int,
        default=WINDOW_DAYS,
        help=f'统计窗口天数（默认 {WINDOW_DAYS}）',
    )
    parser.add_argument(
        '--stale-days',
        type=int,
        default=STALE_DAYS_THRESHOLD,
        help=f'断更告警阈值天数（默认 >{STALE_DAYS_THRESHOLD} 天）',
    )
    parser.add_argument(
        '--t3-low-output',
        type=int,
        default=T3_LOW_OUTPUT_MAX_ITEMS,
        help=f'T3 低产出上限条数（默认 ≤{T3_LOW_OUTPUT_MAX_ITEMS} 条）',
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        as_of_date = parse_iso_date(args.as_of) if args.as_of else None
        if args.month:
            month = args.month.strip()
            validate_month(month)
        elif as_of_date is not None:
            month = f'{as_of_date.year:04d}-{as_of_date.month:02d}'
        else:
            now_bj = datetime.now(BEIJING)
            month = f'{now_bj.year:04d}-{now_bj.month:02d}'

        report = audit_sources(
            month=month,
            channels_path=Path(args.channels),
            bloggers_path=Path(args.bloggers),
            health_path=Path(args.health) if args.health else None,
            archive_dir=Path(args.archive) if args.archive else None,
            events_shadow_dir=Path(args.events_shadow) if args.events_shadow else None,
            as_of=as_of_date,
            window_days=args.window_days,
            stale_days_threshold=args.stale_days,
            t3_low_output_max_items=args.t3_low_output,
        )
        md_path, json_path = write_audit_reports(report, Path(args.out))
    except ValueError as exc:
        print(f'参数错误：{exc}', file=sys.stderr)
        return 2

    print(json.dumps({
        'ok': True,
        'month': report['month'],
        'window': report['window'],
        'md_path': str(md_path),
        'json_path': str(json_path),
        'summary': {
            'total_sources': report['summary']['total_sources'],
            'total_items_30d': report['summary']['total_items_30d'],
            'total_shadow_refs': report['summary']['total_shadow_refs'],
            'stale_over_7d_count': report['summary']['stale_over_7d_count'],
            't3_drop_candidate_count': report['summary']['t3_drop_candidate_count'],
        },
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
