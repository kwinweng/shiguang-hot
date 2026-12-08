#!/usr/bin/env python3
"""一次性恢复：把旧版执行器因 HTTP 402 卡住的普通待译条目放回可领取状态。

  python tools/recover_refused_translations.py --log translate.log               # 只预演
  python tools/recover_refused_translations.py --log translate.log --execute N   # N 为预演给出的条数

须与翻译例程使用相同的 REBANG_REPO 和 --cache。本工具不联网、不发翻译请求；执行后由下一轮翻译领取。
旧版把所有失败都记成 unknown，状态库里没有原因，所以用日志逐轮对账：
- 只有 402 一种错误的轮次，失败条目全部是 402，计入应恢复条数；
- 其他有失败的轮次（含 402 与别的错误混在一起的），日志必须列全失败 key，这些 key 全部排除；列不全就拒绝。
排除后剩下的卡住条目数必须与应恢复条数完全相等，日志里的 402 抽样 key 也必须都在其中，否则拒绝。
对不上就保持原样：宁可少译，不重发可能已计费的请求。
写入走状态库自己的事务与校验，全部成功或全部不变。不要用旧备份替换状态库来“撤销”。
退出码：0 正常；2 对账不符或状态库不可用，未改动；3 翻译正在运行；4 找不到翻译锁或日志。
"""
import argparse
import fcntl
import json
import os
import sys
from pathlib import Path

REPO = os.environ.get('REBANG_REPO', str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rebang.translate import Cache, list_pending  # noqa: E402
from rebang.translate.request_state import RequestStore, StoreUnavailable  # noqa: E402
from tools.translate_deepseek import row_request_key  # noqa: E402


class Unexplained(RuntimeError):
    """The log cannot prove which stuck rows were refused."""


def read_rounds(text):
    """Return (402 row count, sampled 402 cache keys, cache keys that failed otherwise)."""
    count, sampled, excluded = 0, set(), set()
    for line in text.splitlines():
        try:
            stats = json.loads(line)
        except ValueError:
            continue
        if not isinstance(stats, dict) or not stats.get('failed'):
            continue
        failed, keys = stats['failed'], stats.get('failed_keys') or []
        if stats.get('refused') == failed:
            continue  # 新版执行器已把这些条目记为可再次领取。
        if 'refused' not in stats and set(stats.get('errors') or ()) == {'http 402'}:
            count += failed
            sampled.update(keys)
        elif len(keys) == failed:
            excluded.update(keys)
        else:
            raise Unexplained('a round with other failures does not list every failed key')
    if sampled & excluded:
        raise Unexplained('the same key failed with 402 and otherwise')
    return count, sampled, excluded


def select(store, cache, text):
    """Return the pending rows proven to be stuck on 402, or raise Unexplained."""
    count, sampled, excluded = read_rounds(text)
    rows = [row for row in list_pending(cache) if row['key'] not in excluded]
    stuck = store.legacy_unknown_keys(row_request_key(row) for row in rows)
    rows = [row for row in rows if row_request_key(row) in stuck]
    if len(rows) != count:
        raise Unexplained('log explains %d rows but %d are stuck' % (count, len(rows)))
    if not sampled <= {row['key'] for row in rows}:
        raise Unexplained('a logged 402 key is not among the stuck rows')
    return rows, len(excluded)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--log', required=True, help='翻译例程的完整日志（只读）')
    ap.add_argument('--cache', default=None)
    ap.add_argument('--execute', type=int, metavar='N', default=None, help='真正执行；N 必须等于预演条数')
    args = ap.parse_args(argv)

    def finish(code, **report):
        print(json.dumps(report, ensure_ascii=False))
        return code

    try:
        # 与执行器同一把锁；只打开已有文件，目录配错时不会新建。
        lock = open(Path(REPO) / 'var/rebang/translate/.translate.lock')
        text = Path(args.log).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return finish(4, error='translate lock or log not found')
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return finish(3, error='a translate run is active')
        store = RequestStore(Path(REPO) / 'var/rebang/translate-private/requests.sqlite3')
        try:
            rows, excluded = select(store, Cache(args.cache), text)
            report = {'recoverable': len(rows), 'source_chars': sum(len(row['src']) for row in rows),
                      'excluded': excluded}
            if args.execute is None:
                return finish(0, mode='preview', **report)
            if args.execute != len(rows):
                return finish(2, error='--execute does not match the preview count', **report)
            store.mark_refused([row_request_key(row) for row in rows])
        except (Unexplained, StoreUnavailable) as exc:
            return finish(2, error=str(exc))
        return finish(0, mode='executed', **report)


if __name__ == '__main__':
    sys.exit(main())
