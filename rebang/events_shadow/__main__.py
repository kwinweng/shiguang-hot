"""生产 CLI 入口：python3 -m rebang.events_shadow

安全收口：
- 仅暴露收紧参数（--max-runs <= 4、--max-tokens <= 180000、--max-single-tokens <= 42000、--dry-run）；
- 严禁通过 CLI 覆写时钟、窗口天数、输入/输出目录或预检日志路径（相关隔离仅限单测调 Python API run_shadow()）；
- 运行态窗外/降级熔断/超限/任何网关错误均输出脱敏 JSON 并退出 0，绝不回退 DeepSeek。
"""
from __future__ import annotations

import argparse
import json
import sys

from rebang.events_shadow.cluster import (
    DEFAULT_MAX_RUNS,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TOKENS_PER_RUN,
    DEFAULT_TIMEOUT,
    DEFAULT_WINDOW_DAYS,
    MAX_MODEL_ITEMS,
    MAX_TIMEOUT,
    MIN_TIMEOUT,
    ROOT,
    run_shadow,
)


def _bounded_int(name: str, *, low: int, high: int):
    def _parse(raw: str) -> int:
        try:
            value = int(raw)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f'{name} must be an integer') from exc
        if not (low <= value <= high):
            raise argparse.ArgumentTypeError(f'{name} must be within [{low}, {high}]')
        return value

    return _parse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python3 -m rebang.events_shadow',
        description='拾光资讯 L4-Shadow 离线事件归并影子脚本（仅允许收紧配额与演练，零 DeepSeek 降级）',
    )
    parser.add_argument(
        '--max-runs',
        type=_bounded_int('--max-runs', low=1, high=DEFAULT_MAX_RUNS),
        default=DEFAULT_MAX_RUNS,
        help=f'3 天窗口内最大网关调用次数（硬顶 {DEFAULT_MAX_RUNS}，仅允许收紧）',
    )
    parser.add_argument(
        '--max-tokens',
        type=_bounded_int('--max-tokens', low=1, high=DEFAULT_MAX_TOKENS),
        default=DEFAULT_MAX_TOKENS,
        help=f'3 天窗口内最大总 Token 数（硬顶 {DEFAULT_MAX_TOKENS}，仅允许收紧）',
    )
    parser.add_argument(
        '--max-single-tokens',
        type=_bounded_int('--max-single-tokens', low=1, high=DEFAULT_MAX_TOKENS_PER_RUN),
        default=DEFAULT_MAX_TOKENS_PER_RUN,
        help=f'单次调用 Token 上限（硬顶 {DEFAULT_MAX_TOKENS_PER_RUN}，仅允许收紧）',
    )
    parser.add_argument(
        '--max-model-items',
        type=_bounded_int('--max-model-items', low=1, high=MAX_MODEL_ITEMS),
        default=MAX_MODEL_ITEMS,
        help=f'单次送模型未覆盖条目上限（硬顶 {MAX_MODEL_ITEMS}，仅允许收紧）',
    )
    parser.add_argument(
        '--timeout',
        type=_bounded_int('--timeout', low=MIN_TIMEOUT, high=MAX_TIMEOUT),
        default=DEFAULT_TIMEOUT,
        help=f'单次网关请求超时秒数（[{MIN_TIMEOUT}, {MAX_TIMEOUT}]）',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='仅执行护栏检查、规则基线与 Token 估算，不发起网关请求也不写账本/产物',
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        result = run_shadow(
            root=ROOT,
            window_days=DEFAULT_WINDOW_DAYS,
            max_runs=args.max_runs,
            max_tokens=args.max_tokens,
            max_tokens_per_run=args.max_single_tokens,
            max_model_items=args.max_model_items,
            timeout=args.timeout,
            dry_run=args.dry_run,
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
