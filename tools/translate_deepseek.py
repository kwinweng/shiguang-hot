#!/usr/bin/env python3
"""拾光资讯：用 DeepSeek Flash（OpenAI 兼容接口）清 var/rebang/translate/pending.json。

沿用已实测的批量翻译实现。密钥只从环境变量读（默认 REBANG_TRANSLATE_API_KEY），
只放在内存里的请求头，不打印、不写盘。默认使用本仓库，不依赖旧机器目录。

  var/rebang/venv/bin/python tools/translate_deepseek.py [--limit N] [--max-minutes M]

默认消费普通队列；--segments 只消费目标为 zh 的私有段，不写普通缓存。
两条队列使用同一预先配置的私有请求库，不自动创建或重试已领取的请求。
旧库不自动迁移、不支持段级队列；只认识旧格式的状态层会拒绝新版库。
回退不得替换、清空或独立还原请求库；也不得重新启用不经状态层直接发送的旧运行器。
在同一事务内验证状态、领取整批；提交后直接发送，不再做独立验票。
提交前已回填的条目不发；提交后的回填只使迟到回包失效，不保证取消外部发送。
提交至发送之间若进程崩溃，无法证明未发出，保留领取记录，不自动重发。
退出码：0 正常（含没有待译）；2 有待译但无进展（保留 pending）；3 锁被占用；4 配置缺失。
最后一行打印 JSON 摘要：done / failed / remaining / secs / requests / prompt_tokens / completion_tokens 等。
"""
import argparse
import fcntl
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlsplit

REPO = os.environ.get('REBANG_REPO', str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, REPO)
from rebang.translate import Cache, list_pending  # noqa: E402
from rebang.translate.reply import ReplyState, parse_reply  # noqa: E402
from rebang.translate.request_state import RequestStore, StoreUnavailable, request_key  # noqa: E402

TARGET = 'zh'
MODEL = 'deepseek-flash'  # 固定本人批准的模型，不能仅凭名字含 flash 就放行。

SYSTEM = (
    '你是专业的英译中新闻编辑。把用户给的 JSON 对象里每个值从英文（或其他外语）忠实翻译成简体中文，'
    '键保持不变，只输出同样键的 JSON 对象，不要输出任何其他内容。\n'
    '要求：\n'
    '1. 忠实、通顺、自然，不增删内容，不加评论或解释，不总结。\n'
    '2. 地名、国家、机构通称、话题词、普通名词即使很短也要译成中文（例如 Middle East→中东，'
    'Gaza→加沙，Climate→气候，Business→商业，Supreme Court→最高法院）。\n'
    '3. 产品名、公司名、软件/仓库名、代码、命令、URL、@用户名、#话题标签保持原文'
    '（例如 GitHub、OpenAI、Claude Code、Vikunja、owner/repo）。常见人名可用通行中文译名，没把握就保留原文。\n'
    '4. 保留原有换行、Markdown、列表符号和链接。\n'
    '5. 原文已是中文或只有链接/符号时原样返回。'
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随任何跳转：urllib 跳转时会把 Authorization 头原样带到新地址。"""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


class CallError(RuntimeError):
    """一次请求失败；usage 为服务端已返回的用量（没有回包时为空）。"""

    def __init__(self, msg, usage=None):
        super().__init__(msg)
        self.usage = usage or {}


class PartialCallError(CallError):
    """Confirmed truncation with any unambiguous translations in their original slots."""

    def __init__(self, translations, usage):
        super().__init__('missing item', usage)
        self.translations = translations


def valid_translation(value):
    return isinstance(value, str) and bool(value.strip())


def die(code, msg):
    print(json.dumps({'error': msg}, ensure_ascii=False))
    sys.exit(code)


class DeepSeek:
    def __init__(self, url, model, key, effort, timeout):
        self.url, self.model, self._key, self.effort, self.timeout = url, model, key, effort, timeout

    def call(self, texts):
        """texts: list[str] -> (list[str], usage dict)。失败抛 CallError（信息不含密钥，带已返回的用量）。"""
        payload = {str(i + 1): t for i, t in enumerate(texts)}
        n_chars = sum(len(t) for t in texts)
        body = {
            'model': self.model,
            'messages': [{'role': 'system', 'content': SYSTEM},
                         {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
            'response_format': {'type': 'json_object'},
            'max_tokens': min(65536, max(2048, n_chars * 2 + 1024)),
            'stream': False,
        }
        if self.effort == 'none':
            body['thinking'] = {'type': 'disabled'}
            body['temperature'] = 0.2
        else:
            body['reasoning_effort'] = self.effort
        req = urllib.request.Request(self.url, data=json.dumps(body).encode('utf-8'), method='POST',
                                     headers={'Content-Type': 'application/json',
                                              'Authorization': 'Bearer ' + self._key})
        try:
            with OPENER.open(req, timeout=self.timeout) as resp:
                reply = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise CallError('http %s' % e.code) from None
        except Exception as e:  # noqa: BLE001
            raise CallError('network %s' % type(e).__name__) from None
        usage = (reply.get('usage') if isinstance(reply, dict) else None) or {}
        try:
            choice = reply['choices'][0]
            finish = choice.get('finish_reason')
            if finish not in (None, 'stop', 'length'):
                raise CallError('finish %s' % finish, usage)
            parsed = parse_reply(choice['message'].get('content'))
        except CallError:
            raise
        except Exception as e:  # noqa: BLE001
            raise CallError('bad reply %s' % type(e).__name__, usage) from None
        if parsed.state is ReplyState.INVALID:
            raise CallError('bad translation reply', usage)
        slots = [parsed.slots.get(key) for key in payload]
        translations = [zh.strip() if valid_translation(zh) else None for zh in slots]
        if parsed.state is ReplyState.TRUNCATED:
            if finish == 'stop':
                raise CallError('incomplete translation reply', usage)
            raise PartialCallError(translations, usage)
        if None in translations:
            raise CallError('missing item', usage)
        return translations, usage


def batches(rows, max_items, max_chars):
    cur, size = [], 0
    for r in rows:
        n = len(r['src'])
        if n > max_chars:  # 长正文单独一批
            yield [r]
            continue
        if cur and (len(cur) >= max_items or size + n > max_chars):
            yield cur
            cur, size = [], 0
        cur.append(r)
        size += n
    if cur:
        yield cur


def row_request_key(row):
    return request_key(row['src'], row.get('src_lang', 'en'), TARGET)


def translate_batch(store, rows, send):
    """Send only newly claimed rows; return accepted replies owned by this caller."""
    try:
        claims = store.claim_batch(row_request_key(row) for row in rows)
        claimed = [(row, claim.ticket) for row, claim in zip(rows, claims) if claim.ticket is not None]
    except StoreUnavailable:
        return [(row, None) for row in rows], [], 'private request store unavailable'
    if not claimed:
        return [], [], None

    try:
        try:
            translations, usage = send([row['src'] for row, _ in claimed])
            partial, err = False, None
        except PartialCallError as exc:
            translations, usage = exc.translations, exc.usage
            partial, err = True, str(exc)
        if (not isinstance(translations, (list, tuple)) or len(translations) != len(claimed)
                or any(not (valid_translation(zh) or (partial and zh is None)) for zh in translations)):
            raise CallError('invalid translation batch', usage)
    except Exception as exc:  # Sending may already have incurred usage. Never replay this batch.
        translations, usage = [None] * len(claimed), getattr(exc, 'usage', None)
        err = str(exc) if isinstance(exc, CallError) else type(exc).__name__

    outcomes = []
    for (_, ticket), zh in zip(claimed, translations):
        if zh is not None:
            try:
                zh.encode('utf-8')
            except UnicodeError:
                # An unencodable reply must not roll back its valid batch peers.
                outcomes.append((ticket, 'unknown', None))
                err = 'invalid translation encoding'
                continue
        outcomes.append((ticket, 'unknown' if zh is None else 'completed', zh))
    try:
        accepted = store.finish_batch(outcomes)
    except StoreUnavailable:
        return [(row, None) for row, _ in claimed], [usage], 'private request result was not saved'
    return [(row, zh if saved else None)
            for (row, _), (_, _, zh), saved in zip(claimed, outcomes, accepted)], [usage], err


def segment_rows(store):
    return [{'src': entry.text, 'src_lang': entry.source, 'key': entry.key}
            for entry in store.pending_segments() if entry.target == TARGET]


def translate_segments(store, send, *, rows=None):
    """Process private rows without returning their translations to the caller."""
    if rows is None:
        try:
            rows = segment_rows(store)
        except StoreUnavailable:
            return [], [], 'private request store unavailable'
    res, usages, err = translate_batch(store, rows, send)
    return [(row, bool(zh)) for row, zh in res], usages, 'private translation failed' if err else None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=None, help='本轮最多译多少段（默认全部 pending）')
    ap.add_argument('--max-minutes', type=float, default=40)
    ap.add_argument('--threads', type=int, default=4)
    ap.add_argument('--batch-items', type=int, default=20)
    ap.add_argument('--batch-chars', type=int, default=3500)
    ap.add_argument('--effort', default=os.environ.get('REBANG_TRANSLATE_EFFORT', 'none'),
                    choices=['none', 'low', 'high'], help='none=关闭思考（默认，翻译够用且最省）')
    ap.add_argument('--timeout', type=int, default=180)
    ap.add_argument('--max-consecutive-fail', type=int, default=6)
    ap.add_argument('--usage-log', default=str(Path(REPO) / 'var/rebang/logs/deepseek-usage.jsonl'))
    ap.add_argument('--cache', default=None)
    ap.add_argument('--segments', action='store_true', help='只处理私有段级翻译队列，不读写普通缓存')
    args = ap.parse_args(argv)
    limit = None if args.limit is None else max(0, args.limit)

    url = os.environ.get('REBANG_TRANSLATE_URL', 'https://api.deepseek.com/chat/completions')
    model = os.environ.get('REBANG_TRANSLATE_MODEL', 'deepseek-flash')
    key = os.environ.get(os.environ.get('REBANG_TRANSLATE_KEY_ENV', 'REBANG_TRANSLATE_API_KEY'))
    if model != MODEL:
        die(4, 'model must be exactly %s' % MODEL)  # 不回显输入值，以免误填的密钥被打印
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname:
        die(4, 'translate url must be https')
    if not key:
        die(4, 'api key env not set')
    engine = 'openai-compatible:%s' % model

    os.chdir(REPO)
    lock_path = os.path.join(REPO, 'var/rebang/translate/.translate.lock')
    Path(lock_path).parent.mkdir(parents=True, exist_ok=True)
    lock = open(lock_path, 'a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        die(3, 'another translate run holds %s' % lock_path)

    t0 = time.time()
    deadline = t0 + args.max_minutes * 60
    store = RequestStore(Path(REPO) / 'var/rebang/translate-private/requests.sqlite3')
    cache = None if args.segments else Cache(args.cache)
    if args.segments:
        try:
            pending = segment_rows(store)
        except StoreUnavailable:
            die(2, 'private request store unavailable')
        rows, total_pending = pending[:limit], len(pending)
    else:
        pending, total_pending = list_pending(cache), len(cache.pending)
        if pending:
            try:
                eligible = store.unclaimed_keys(row_request_key(row) for row in pending)
            except StoreUnavailable:
                die(2, 'private request store unavailable')
            pending = [row for row in pending if row_request_key(row) in eligible]
        rows = pending[:limit]
    client = DeepSeek(url, model, key, args.effort, args.timeout)
    stats = {'done': 0, 'failed': 0, 'requests': 0, 'prompt_tokens': 0, 'completion_tokens': 0,
             'cache_hit_tokens': 0, 'reasoning_tokens': 0}
    failed_keys = []
    consecutive = 0
    stopped = None

    def num(v):
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    def add_usage(u):
        u = u if isinstance(u, dict) else {}
        details = u.get('completion_tokens_details')
        stats['requests'] += 1
        stats['prompt_tokens'] += num(u.get('prompt_tokens'))
        stats['completion_tokens'] += num(u.get('completion_tokens'))
        stats['cache_hit_tokens'] += num(u.get('prompt_cache_hit_tokens'))
        stats['reasoning_tokens'] += num(details.get('reasoning_tokens') if isinstance(details, dict) else 0)

    def work(batch):
        if args.segments:
            return translate_segments(store, client.call, rows=batch)
        return translate_batch(store, batch, client.call)

    todo = list(batches(rows, args.batch_items, args.batch_chars))
    errors = {}
    last_save = time.time()
    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        it = iter(todo)
        running = set()

        def submit_next():
            if stopped or time.time() > deadline:
                return False
            b = next(it, None)
            if b is None:
                return False
            running.add(pool.submit(work, b))
            return True

        for _ in range(args.threads):
            submit_next()
        while running:
            fut = next(as_completed(running))
            running.discard(fut)
            res, usages, err = fut.result()
            for u in usages:
                add_usage(u)
            for row, zh in res:  # 只在主线程写缓存
                if zh:
                    if cache is not None:
                        cache.put(row['src'], row.get('src_lang', 'en'), zh, engine)
                    stats['done'] += 1
                else:
                    stats['failed'] += 1
                    if cache is not None:
                        failed_keys.append(row['key'])
            if err:
                errors[err] = errors.get(err, 0) + 1
                consecutive += 1
                if consecutive >= args.max_consecutive_fail:
                    stopped = 'consecutive failures'
            else:
                consecutive = 0
            if cache is not None and time.time() - last_save > 60:
                cache.save(tolerate_pending_io=True)
                last_save = time.time()
            if time.time() > deadline and not stopped:
                stopped = 'max-minutes'
            submit_next()
    if cache is None:
        try:
            remaining = len(segment_rows(store))
        except StoreUnavailable:
            die(2, 'private request store unavailable')
    else:
        cache.save(tolerate_pending_io=True)
        remaining = len(Cache(args.cache).pending)
    summary = {
        'model': model, 'effort': args.effort, 'pending_before': total_pending, 'selected': len(rows),
        **stats, 'remaining': remaining, 'secs': round(time.time() - t0, 1),
        'stopped': stopped, 'errors': errors, 'failed_keys': failed_keys[:20],
        'at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
    }
    try:
        Path(args.usage_log).parent.mkdir(parents=True, exist_ok=True)
        with open(args.usage_log, 'a', encoding='utf-8') as f:
            f.write(json.dumps(summary, ensure_ascii=False) + '\n')
    except OSError:
        pass
    print(json.dumps(summary, ensure_ascii=False))
    if stopped == 'consecutive failures' or (stats['done'] == 0 and rows):
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
