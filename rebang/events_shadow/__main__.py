"""CLI 入口：python3 -m rebang.events_shadow

纯离线影子模式：窗外、降级熔断、超限或任何网关异常均记录脱敏状态并退出 0，绝不阻断任何管线，
绝不回退 DeepSeek，绝不写 site-v11/data/，回滚仅停跑留档不删文件。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from rebang.events_shadow.cluster import (
    DEFAULT_BRIEF_LOG_PATH,
    DEFAULT_MAX_RUNS,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TOKENS_PER_RUN,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SITE_DATA_DIR,
    DEFAULT_TIMEOUT,
    DEFAULT_WINDOW_DAYS,
    MAX_MODEL_ITEMS,
    run_shadow,
)


def _parse_now(value: str | None) -> datetime | None:
    if not value:
        return None
    moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError('timestamp must include timezone')
    return moment


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='python3 -m rebang.events_shadow',
        description='拾光资讯 L4-Shadow 离线事件归并影子脚本（只读公开目录，零 DeepSeek 降级）',
    )
    parser.add_argument('--site-data', default=str(DEFAULT_SITE_DATA_DIR), help='已发布公开中文数据目录（默认 site-v11/data）')
    parser.add_argument('--output-dir', default=str(DEFAULT_OUTPUT_DIR), help='影子输出与账本目录（默认 var/rebang/events-shadow）')
    parser.add_argument('--brief-log', default=str(DEFAULT_BRIEF_LOG_PATH), help='预检用 brief.jsonl 路径')
    parser.add_argument(
        '--translate-log',
        action='append',
        default=None,
        help='可选预检用翻译日志路径（可重复传入）',
    )
    parser.add_argument('--now', default=None, help='注入带时区 ISO 时间戳（测试用）')
    parser.add_argument('--window-days', type=int, default=DEFAULT_WINDOW_DAYS)
    parser.add_argument('--max-runs', type=int, default=DEFAULT_MAX_RUNS)
    parser.add_argument('--max-tokens', type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument('--max-tokens-per-run', type=int, default=DEFAULT_MAX_TOKENS_PER_RUN)
    parser.add_argument('--max-model-items', type=int, default=MAX_MODEL_ITEMS)
    parser.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    try:
        now = _parse_now(args.now)
        # CLI 严守硬顶上限：只允许收紧，禁止突破 4 次 / 180K / 单次 42K 批准上限
        bounded_max_runs = min(args.max_runs, DEFAULT_MAX_RUNS)
        bounded_max_tokens = min(args.max_tokens, DEFAULT_MAX_TOKENS)
        bounded_max_tokens_per_run = min(args.max_tokens_per_run, DEFAULT_MAX_TOKENS_PER_RUN)
        result = run_shadow(
            site_data_dir=args.site_data,
            output_dir=args.output_dir,
            brief_log_path=args.brief_log,
            translate_log_paths=args.translate_log,
            now=now,
            window_days=args.window_days,
            max_runs=bounded_max_runs,
            max_tokens=bounded_max_tokens,
            max_tokens_per_run=bounded_max_tokens_per_run,
            max_model_items=args.max_model_items,
            timeout=args.timeout,
            allow_loopback=False,
        )
    except Exception as exc:  # noqa: BLE001
        result = {
            'status': 'error',
            'reason': f'cli_error:{type(exc).__name__}',
            'deepseek_fallback_disabled': True,
        }

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
