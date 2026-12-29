#!/usr/bin/env python3
"""拾光资讯：用 DeepSeek Flash（OpenAI 兼容接口）清 var/rebang/translate/pending.json。

沿用已实测的批量翻译实现。密钥只从环境变量读（默认 REBANG_TRANSLATE_API_KEY），
只放在内存里的请求头，不打印、不写盘。默认使用本仓库，不依赖旧机器目录。

  var/rebang/venv/bin/python tools/translate_deepseek.py [--limit N] [--max-minutes M]

默认消费普通队列；--segments 只消费目标为 zh 的私有段，不写普通缓存。
两条队列使用同一预先配置的私有请求库，不自动创建。仅本轮确认截断且结算为未知的缺段可补发一次。
旧库不自动迁移、不支持段级队列；只认识旧格式的状态层会拒绝新版库。
回退不得替换、清空或独立还原请求库；也不得重新启用不经状态层直接发送的旧运行器。
在同一事务内验证状态、领取整批；提交后直接发送，不再做独立验票。
提交前已回填的条目不发；提交后的回填只使迟到回包失效，不保证取消外部发送。
提交至发送之间若进程崩溃，无法证明未发出，保留领取记录，不自动重发。
服务端明确拒绝（401/402/429，未翻译也未计费）的条目记为 failed，下一轮可再次领取；
同时立即停止本轮派发，所以余额长期不足时每轮最多空发 --threads 个请求。
其余失败记为 unknown，可能已计费或重发无用，不自动重发。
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
from functools import partial
from pathlib import Path
from threading import Lock, local
from urllib.parse import urlsplit

REPO = os.environ.get('REBANG_REPO', str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, REPO)
from rebang.ai_gateway import (  # noqa: E402
    DEFAULT_TRANSLATE_MODEL,
    ENV_GATEWAY_TRANSLATE_MODEL,
    GATEWAY_MAX_OUTPUT_TOKENS,
    MAX_RESPONSE_BYTES,
    GatewayConfig,
    GatewayConfigError,
    GatewayRedirectError,
    classify_gateway_http_error,
    classify_gateway_transport_error,
    format_fallback_event,
    opener_for_gateway,
    resolve_gateway_config,
    sanitize_finish_reason,
    sanitize_usage,
    strip_deepseek_only_fields,
)
from rebang.translate import Cache, list_pending  # noqa: E402
from rebang.translate.reply import ReplyState, parse_reply  # noqa: E402
from rebang.translate.request_state import RequestStore, StoreLocked, StoreUnavailable, request_key  # noqa: E402

TARGET = 'zh'
MODEL = 'deepseek-flash'  # 固定本人批准的模型，不能仅凭名字含 flash 就放行。

SYSTEM = (
    '你是专业的英译中编辑。把用户给的 JSON 对象里每个值从英文（或其他外语）忠实翻译成简体中文，'
    '键保持不变，每个键独立翻译、绝不跨键合并、借用或补充上下文，只输出同样键的 JSON 对象且键一个不少，'
    '不要输出任何其他内容。\n'
    '要求：\n'
    '1. 忠实、通顺、自然，不增删内容，不加评论或解释，不总结。'
    '消除英文长难句倒装与机械直译，只在同段内拆成自然流畅的中文短句；'
    '俗语、习语与比喻直接意译，不附英文原句。'
    '按原文体裁区分语气：新闻与文章用自然流畅的中文书面语，评论、引语、短帖保留原有口吻与语气，不生硬套用统一书面腔。\n'
    '2. 地名、国家、机构通称、话题词、普通名词即使很短也要译成中文（例如 Middle East→中东，'
    'Gaza→加沙，Climate→气候，Business→商业，Supreme Court→最高法院）。\n'
    '3. 有通行中文名优先用中文名；产品名、公司名、软件/仓库名、代码、命令、URL、@用户名、#话题标签按需保持原文'
    '（例如 GitHub、OpenAI、Claude Code、Vikunja、owner/repo），常见人名可用通行中文译名，没把握就保留原文；'
    '不得强行截断或篡改专有名词，确需括注英文时最多 2 词，绝不输出纯英文行。\n'
    '4. 严格保留原有换行、Markdown、列表符号和链接，绝不增、删或合并原有换行符。\n'
    '5. 原文已是中文或只有链接/符号时原样返回。'
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随任何跳转：urllib 跳转时会把 Authorization 头原样带到新地址。"""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)

# 鉴权失败、余额不足、限流：服务端在推理前就拒绝，没有译文也不计费，且与条目内容无关。
# 400/413/422 重发同样会失败；408/5xx、跳转和未列出的状态码不能证明没有处理过。
REFUSED_HTTP = frozenset({401, 402, 429})


class CallError(RuntimeError):
    """一次请求失败；usage 为服务端已返回的用量（没有回包时为空）。"""

    def __init__(self, msg, usage=None):
        super().__init__(msg)
        self.usage = usage or {}


class RequestRefused(CallError):
    """The server refused the request before translating or billing it."""


class PartialCallError(CallError):
    """Confirmed truncation with any unambiguous translations in their original slots."""

    def __init__(self, translations, usage):
        super().__init__('missing item', usage)
        self.translations = translations


class RetryDeadlineExpired(Exception):
    """A granted retry was stopped before opening the HTTP request."""


class _GatewayFallbackRequired(Exception):
    """Internal signal that a gateway request failed with a fallback-eligible error."""

    def __init__(self, decision, error_text):
        super().__init__(error_text)
        self.decision = decision
        self.error_text = error_text


def valid_translation(value):
    return isinstance(value, str) and bool(value.strip())


def die(code, msg):
    print(json.dumps({'error': msg}, ensure_ascii=False))
    sys.exit(code)


def _parse_chat_reply(reply, payload):
    usage = sanitize_usage(reply.get('usage') if isinstance(reply, dict) else None)
    try:
        choice = reply['choices'][0]
        finish = choice.get('finish_reason')
        if finish not in (None, 'stop', 'length'):
            raise CallError('finish %s' % sanitize_finish_reason(finish), usage)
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


class DeepSeek:
    def __init__(self, url, model, key, effort, timeout):
        self.url, self.model, self._key, self.effort, self.timeout = url, model, key, effort, timeout

    def call(self, texts, *, retry_deadline=None):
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
        if retry_deadline is not None and time.time() >= retry_deadline:
            raise RetryDeadlineExpired
        try:
            with OPENER.open(req, timeout=self.timeout) as resp:
                reply = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise (RequestRefused if e.code in REFUSED_HTTP else CallError)('http %s' % e.code) from None
        except Exception as e:  # noqa: BLE001
            raise CallError('network %s' % type(e).__name__) from None
        return _parse_chat_reply(reply, payload)


class GatewayClient:
    """DO 统一 Gemini 网关客户端（禁代理、禁重定向、0 重试、严禁发送 thinking 字段）。"""

    def __init__(self, config: GatewayConfig, timeout: int, *, opener=None):
        self.config = config
        self.timeout = timeout
        self._opener = opener

    def build_body(self, payload: dict, n_chars: int) -> dict:
        return strip_deepseek_only_fields({
            'model': self.config.model,
            'messages': [
                {'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
            ],
            'response_format': {'type': 'json_object'},
            'max_tokens': min(GATEWAY_MAX_OUTPUT_TOKENS, max(2048, n_chars * 2 + 1024)),
            'temperature': 0.2,
            'stream': False,
        })

    def call(self, texts, *, retry_deadline=None):
        payload = {str(i + 1): t for i, t in enumerate(texts)}
        n_chars = sum(len(t) for t in texts)
        body = self.build_body(payload, n_chars)
        req = urllib.request.Request(
            self.config.url,
            data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
            method='POST',
            headers={
                'Content-Type': 'application/json',
                'Authorization': 'Bearer ' + self.config.token,
            },
        )
        if retry_deadline is not None and time.time() >= retry_deadline:
            raise RetryDeadlineExpired
        opener = self._opener if self._opener is not None else opener_for_gateway(self.config)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
        except GatewayRedirectError:
            raise CallError('redirect forbidden') from None
        except urllib.error.HTTPError as e:
            decision = classify_gateway_http_error(e)
            if decision.should_fallback:
                raise _GatewayFallbackRequired(decision, 'http %s' % e.code) from None
            raise (RequestRefused if e.code in REFUSED_HTTP else CallError)('http %s' % e.code) from None
        except Exception as e:  # noqa: BLE001
            decision = classify_gateway_transport_error(e)
            if decision.should_fallback:
                raise _GatewayFallbackRequired(decision, decision.reason) from None
            raise CallError('network %s' % type(e).__name__) from None

        if len(raw_bytes) > MAX_RESPONSE_BYTES:
            raise CallError('reply too large')
        try:
            reply = json.loads(raw_bytes.decode('utf-8'))
        except Exception as e:  # noqa: BLE001
            raise CallError('bad reply %s' % type(e).__name__) from None
        return _parse_chat_reply(reply, payload)


def _emit_fallback_log(event: dict) -> None:
    print(json.dumps(event, ensure_ascii=False), file=sys.stderr)


class GatewayWithFallback:
    """优先调用 DO 网关，遇到 429/5xx/超时/网络错误时记录脱敏日志并自动回退 DeepSeek。"""

    def __init__(self, gateway: GatewayClient, fallback: DeepSeek | None, *, fallback_model: str = MODEL, on_fallback=None):
        self.gateway = gateway
        self.fallback = fallback
        self.fallback_model = fallback_model
        self._on_fallback = on_fallback or _emit_fallback_log
        self._lock = Lock()
        self._local = local()
        self._circuit_open = False
        self.fallback_count = 0
        self.fallback_reasons: dict[str, int] = {}

    @property
    def last_engine(self) -> str:
        return getattr(self._local, 'engine', f'ai-gateway:{self.gateway.config.model}')

    def call(self, texts, *, retry_deadline=None):
        with self._lock:
            use_direct_fallback = self._circuit_open and self.fallback is not None
        if use_direct_fallback:
            self._local.engine = f'openai-compatible:{self.fallback_model}'
            return self.fallback.call(texts, retry_deadline=retry_deadline)

        try:
            self._local.engine = f'ai-gateway:{self.gateway.config.model}'
            return self.gateway.call(texts, retry_deadline=retry_deadline)
        except _GatewayFallbackRequired as fb:
            decision = fb.decision
            available = self.fallback is not None
            event = format_fallback_event(
                component='translate',
                gateway_model=self.gateway.config.model,
                fallback_model=self.fallback_model,
                decision=decision,
                fallback_available=available,
            )
            with self._lock:
                self.fallback_count += 1
                self.fallback_reasons[decision.reason] = self.fallback_reasons.get(decision.reason, 0) + 1
                if decision.trip_circuit and available:
                    self._circuit_open = True
            self._on_fallback(event)
            if not available:
                if decision.http_status in REFUSED_HTTP:
                    raise RequestRefused(fb.error_text) from None
                raise CallError(fb.error_text) from None
            self._local.engine = f'openai-compatible:{self.fallback_model}'
            return self.fallback.call(texts, retry_deadline=retry_deadline)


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


def _store_error_label(prefix, exc):
    kind = 'lock timeout' if isinstance(exc, StoreLocked) else 'store error'
    return f'{prefix}: {kind}'


def row_request_key(row):
    return request_key(row['src'], row.get('src_lang', 'en'), TARGET)


def translate_batch(store, rows, send, *, missing_rows=None, claim_retry=None, refused_rows=None,
                    deferred_saves=None):
    """Send only newly claimed rows; report settled truncation gaps and refusals."""
    try:
        keys = [row_request_key(row) for row in rows]
        tickets = ([claim.ticket for claim in store.claim_batch(keys)]
                   if claim_retry is None else claim_retry(keys))
        claimed = [(row, ticket) for row, ticket in zip(rows, tickets) if ticket is not None]
    except StoreUnavailable as exc:
        return [(row, None) for row in rows], [], _store_error_label('private request store unavailable', exc)
    if not claimed:
        return [], [], None

    missing_slots = ()
    sent, unresolved = True, 'unknown'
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
        if partial and missing_rows is not None and claim_retry is None:
            missing_slots = [i for i, zh in enumerate(translations) if zh is None]
    except RetryDeadlineExpired:
        # The grant was consumed, but no HTTP attempt occurred.
        sent = False
        translations, usage, err = [None] * len(claimed), None, None
    except Exception as exc:  # An indeterminate failure does not authorize a retry.
        translations, usage = [None] * len(claimed), getattr(exc, 'usage', None)
        err = str(exc) if isinstance(exc, CallError) else type(exc).__name__
        if isinstance(exc, RequestRefused):
            unresolved = 'failed'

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
        outcomes.append((ticket, unresolved if zh is None else 'completed', zh))
    usages = [usage] if sent else []
    try:
        accepted = store.finish_batch(outcomes)
    except StoreUnavailable as exc:
        if deferred_saves is not None and isinstance(exc, StoreLocked):
            deferred_saves.append({
                'claimed': claimed,
                'outcomes': outcomes,
                'unresolved': unresolved,
                'err': err,
            })
            return [], usages, None
        return [(row, None) for row, _ in claimed], usages, _store_error_label('private request result was not saved', exc)
    if refused_rows is not None and unresolved == 'failed':
        refused_rows.extend(row for (row, _), saved in zip(claimed, accepted) if saved)
    # An all-unknown reply (including empty length replies) is not a partial success.
    if missing_slots and any(saved and outcome[1] == 'completed'
                             for saved, outcome in zip(accepted, outcomes)):
        missing_rows.extend(claimed[i][0] for i in missing_slots if accepted[i])
    return [(row, zh if saved else None)
            for (row, _), (_, _, zh), saved in zip(claimed, outcomes, accepted)], usages, err


def segment_rows(store):
    return [{'src': entry.text, 'src_lang': entry.source, 'key': entry.key}
            for entry in store.pending_segments() if entry.target == TARGET]


def translate_segments(store, send, *, rows=None, **batch_options):
    """Process private rows without returning their translations to the caller."""
    if rows is None:
        try:
            rows = segment_rows(store)
        except StoreUnavailable as exc:
            return [], [], _store_error_label('private request store unavailable', exc)
    res, usages, err = translate_batch(store, rows, send, **batch_options)
    return [(row, bool(zh)) for row, zh in res], usages, 'private translation failed' if err else None


def main(argv=None, *, allow_loopback=False):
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
    try:
        gw_config = resolve_gateway_config(
            os.environ,
            model_env=ENV_GATEWAY_TRANSLATE_MODEL,
            default_model=DEFAULT_TRANSLATE_MODEL,
            allow_loopback=allow_loopback,
        )
    except GatewayConfigError as exc:
        die(4, str(exc))
    if model != MODEL:
        die(4, 'model must be exactly %s' % MODEL)  # 不回显输入值，以免误填的密钥被打印
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except Exception:  # noqa: BLE001
        die(4, 'translate url must be https')
    if parts.scheme != 'https' or not hostname:
        die(4, 'translate url must be https')
    if not key and gw_config is None:
        die(4, 'api key env not set')
    default_engine = 'openai-compatible:%s' % model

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
    store = RequestStore(
        Path(REPO) / 'var/rebang/translate-private/requests.sqlite3',
        deadline=deadline,
        clock=lambda: time.time(),
    )
    cache = None if args.segments else Cache(args.cache)
    if args.segments:
        try:
            pending = segment_rows(store)
        except StoreUnavailable as exc:
            die(2, _store_error_label('private request store unavailable', exc))
        rows, total_pending = pending[:limit], len(pending)
    else:
        pending, total_pending = list_pending(cache), len(cache.pending)
        if pending:
            try:
                eligible = store.claimable_keys(row_request_key(row) for row in pending)
            except StoreUnavailable as exc:
                die(2, _store_error_label('private request store unavailable', exc))
            pending = [row for row in pending if row_request_key(row) in eligible]
        rows = pending[:limit]
    if gw_config is None:
        client = DeepSeek(url, model, key, args.effort, args.timeout)
    else:
        fallback_client = DeepSeek(url, model, key, args.effort, args.timeout) if key else None
        client = GatewayWithFallback(GatewayClient(gw_config, args.timeout), fallback_client, fallback_model=model)
    stats = {'done': 0, 'requests': 0, 'prompt_tokens': 0, 'completion_tokens': 0,
             'cache_hit_tokens': 0, 'reasoning_tokens': 0}
    failed_rows = {}  # Unresolved rows in first-failure order, not failed attempts.
    refused = 0  # Rows the server refused; the next run may claim them again.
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
        rt = details.get('reasoning_tokens') if isinstance(details, dict) else u.get('reasoning_tokens')
        stats['reasoning_tokens'] += num(rt)

    retry_gate = Lock()

    def claim_retry(keys):
        # Serialize the durable grant with the scheduler's stop decision.
        with retry_gate:
            if stopped:
                return [None] * len(keys)
            return store.claim_retry_batch(keys)

    def work(batch, retry):
        missing_rows, refused_rows, deferred = [], [], []
        opts = {'claim_retry': claim_retry} if retry else {'missing_rows': missing_rows}
        opts['refused_rows'] = refused_rows
        opts['deferred_saves'] = deferred
        send = partial(client.call, retry_deadline=deadline) if retry else client.call
        if args.segments:
            result = translate_segments(store, send, rows=batch, **opts)
        else:
            result = translate_batch(store, batch, send, **opts)
        batch_engine = client.last_engine if isinstance(client, GatewayWithFallback) else default_engine
        return *result, missing_rows, refused_rows, deferred, retry, batch_engine

    todo = list(batches(rows, args.batch_items, args.batch_chars))
    errors = {}
    deferred_saves = []
    last_save = time.time()
    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        it = iter(todo)
        running = set()

        def submit_next(missing_rows=()):
            if stopped or time.time() > deadline:
                return False
            b = missing_rows or next(it, None)
            if b is None:
                return False
            running.add(pool.submit(work, b, bool(missing_rows)))
            return True

        for _ in range(args.threads):
            submit_next()
        while running:
            fut = next(as_completed(running))
            running.discard(fut)
            res, usages, err, missing_rows, refused_rows, deferred, retry, batch_engine = fut.result()
            refused += len(refused_rows)
            for u in usages:
                add_usage(u)
            for item in deferred:
                deferred_saves.append({**item, 'retry': retry, 'batch_engine': batch_engine})
            for row, zh in res:  # 只在主线程写缓存
                if zh:
                    if cache is not None:
                        cache.put(row['src'], row.get('src_lang', 'en'), zh, batch_engine)
                    stats['done'] += 1
                    if retry:
                        failed_rows.pop(row['key'], None)
                else:
                    failed_rows[row['key']] = None
            with retry_gate:
                if err:
                    errors[err] = errors.get(err, 0) + 1
                    consecutive += 1
                    if consecutive >= args.max_consecutive_fail:
                        stopped = 'consecutive failures'
                    elif refused_rows and not stopped:
                        # The cause is the account, not these rows: more sends would be refused too.
                        stopped = 'request refused'
                elif deferred:
                    # Keep counting store lock pressure so we stop issuing new requests if the DB stays locked.
                    consecutive += 1
                    if consecutive >= args.max_consecutive_fail:
                        stopped = 'consecutive failures'
                elif not retry or usages:
                    # A refused retry sent nothing and is not a successful request.
                    consecutive = 0
            if cache is not None and (cache._dirty_entries or cache._dirty_pending) and time.time() - last_save > 60:
                cache.save(tolerate_pending_io=True)
                last_save = time.time()
            if time.time() > deadline and not stopped:
                with retry_gate:
                    stopped = 'max-minutes'
            submit_next(missing_rows)
    deferred_saved = 0
    for item in deferred_saves:
        try:
            accepted = store.finish_batch(item['outcomes'])
        except StoreUnavailable as exc:
            err_label = _store_error_label('private request result was not saved', exc)
            errors[err_label] = errors.get(err_label, 0) + 1
            for row, _ in item['claimed']:
                failed_rows[row['key']] = None
            continue
        deferred_saved += 1
        if item['unresolved'] == 'failed':
            refused += sum(1 for saved in accepted if saved)
        for (row, _), (_, _, zh), saved in zip(item['claimed'], item['outcomes'], accepted):
            if saved and zh:
                if cache is not None:
                    cache.put(row['src'], row.get('src_lang', 'en'), zh, item['batch_engine'])
                stats['done'] += 1
                if item['retry']:
                    failed_rows.pop(row['key'], None)
            else:
                failed_rows[row['key']] = None
        if item['err']:
            err_label = 'private translation failed' if args.segments else item['err']
            errors[err_label] = errors.get(err_label, 0) + 1
    if cache is None:
        try:
            remaining = len(segment_rows(store))
        except StoreUnavailable as exc:
            die(2, _store_error_label('private request store unavailable', exc))
    elif rows or cache._dirty_entries or cache._dirty_pending:
        cache.save(tolerate_pending_io=True)
        remaining = len(Cache(args.cache).pending)
    else:
        try:
            with cache.path.open('rb') as handle:
                handle.read(1)
        except FileNotFoundError:
            pass
        except OSError:
            die(2, 'translation cache unreadable')
        remaining = len(cache.pending)
    summary = {
        'model': gw_config.model if gw_config is not None else model,
        'effort': args.effort, 'pending_before': total_pending, 'selected': len(rows),
        **stats, 'remaining': remaining, 'secs': round(time.time() - t0, 1),
        'stopped': stopped, 'errors': errors, 'failed': len(failed_rows), 'refused': refused,
        'deferred_saves': len(deferred_saves), 'deferred_saved': deferred_saved,
        'failed_keys': list(failed_rows)[:20] if cache is not None else [],
        'at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
    }
    if isinstance(client, GatewayWithFallback):
        summary.update({
            'provider': 'ai-gateway+deepseek-fallback' if client.fallback_count else 'ai-gateway',
            'gateway_model': gw_config.model,
            'fallback_model': model,
            'gateway_fallbacks': client.fallback_count,
            'gateway_fallback_reasons': dict(client.fallback_reasons),
        })
    try:
        Path(args.usage_log).parent.mkdir(parents=True, exist_ok=True)
        with open(args.usage_log, 'a', encoding='utf-8') as f:
            f.write(json.dumps(summary, ensure_ascii=False) + '\n')
    except OSError:
        pass
    print(json.dumps(summary, ensure_ascii=False))
    if stopped in ('consecutive failures', 'request refused') or (stats['done'] == 0 and rows):
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
