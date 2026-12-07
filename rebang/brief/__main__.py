"""CLI 入口：python3 -m rebang.brief [--in ...] [--archive-dir ...] [--state-dir ...]

默认安全降级退出码为 0，绝不阻断每小时 :05 主站发布管线。
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from rebang.brief.generate import (
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_LOG_PATH,
    DEFAULT_MIN_HOUR,
    DEFAULT_STATE_DIR,
    DEFAULT_TIMEOUT,
    KEEP_DAYS,
    generate_brief,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_IN = ROOT / 'var' / 'rebang' / 'in'


def _parse_now(value):
    if not value:
        return None
    moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError('timestamp must include timezone')
    return moment


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python3 -m rebang.brief', description='生成拾光资讯每日简报')
    parser.add_argument('--in', dest='in_dir', default=str(DEFAULT_IN))
    parser.add_argument('--archive-dir', default=str(DEFAULT_ARCHIVE_DIR))
    parser.add_argument('--state-dir', default=str(DEFAULT_STATE_DIR))
    parser.add_argument('--log', default=str(DEFAULT_LOG_PATH))
    parser.add_argument('--min-hour', type=int, default=DEFAULT_MIN_HOUR)
    parser.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument('--keep-days', type=int, default=KEEP_DAYS)
    parser.add_argument('--now', default=None, help='ISO 时间戳（测试用）')
    parser.add_argument('--force', action='store_true', help='忽略当日幂等锁强制重跑（仅手动调试用）')
    parser.add_argument('--fixture', action='store_true', help='允许使用契约 fixture（仅测试用）')
    parser.add_argument('--strict-exit', action='store_true', help='降级时返回非 0（默认 0，不阻塞发布）')
    args = parser.parse_args(argv)

    try:
        now = _parse_now(args.now)
        result = generate_brief(
            in_dir=args.in_dir,
            archive_dir=args.archive_dir,
            state_dir=args.state_dir,
            log_path=args.log,
            now=now,
            min_hour=args.min_hour,
            timeout=args.timeout,
            keep_days=args.keep_days,
            force=args.force,
            use_fixture=args.fixture,
        )
    except Exception as exc:  # noqa: BLE001
        result = {'status': 'degraded', 'reason': f'cli_error:{type(exc).__name__}'}

    print(json.dumps(result, ensure_ascii=False))
    if args.strict_exit and result.get('status') == 'degraded':
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
