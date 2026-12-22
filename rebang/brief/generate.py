"""拾光资讯：每日简报生成器（仅消费统一中文公开出版闸门产物）。

安全与稳定性红线：
1. 仅从已通过 rebang.chinese_news.site_item 的公开条目选取候选池，绝不读 tg.db 或未译英文原文。
2. 固定使用 deepseek-flash（不启用推理高价模型），密钥仅从环境变量读入内存，不打印、不落盘；
   使用不跟随重定向的 HTTP Opener，避免 Authorization 头泄露。
3. 每日北京时间仅在清晨窗口后最多调用 1 次模型（fcntl 进程锁 + 当日原子占位锁 + 当日缓存）。
4. 对模型输出做严格校验：item_id 必须来自当日公开候选池，所有公开文案必须通过 public_text 中文门槛，
   URL 与作者/来源等元数据回填候选池权威值，防幻觉编造或外文泄露。
5. 任何失败、超时、缺 key、输出不合法或无新稿均安全降级、保留近 7 天历史产物，绝不阻断 :05 发布。
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from rebang.ai_gateway import (
    DEFAULT_BRIEF_MODEL,
    ENV_GATEWAY_BRIEF_MODEL,
    MAX_RESPONSE_BYTES,
    GatewayConfig,
    GatewayConfigError,
    GatewayFallbackDecision,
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
from rebang.chinese_news import public_text
from rebang.contract import schema
from rebang.site.highlights import corroborated_ids

ROOT = Path(__file__).resolve().parents[2]
BEIJING = timezone(timedelta(hours=8))

BRIEF_SCHEMA = 'rebang.brief/1'
BRIEF_INDEX_SCHEMA = 'rebang.brief-index/1'
MODEL = 'deepseek-flash'  # 固定批准模型，严禁改为高价模型
DEFAULT_URL = 'https://api.deepseek.com/chat/completions'
DEFAULT_KEY_ENV = 'REBANG_TRANSLATE_API_KEY'
DEFAULT_ARCHIVE_DIR = ROOT / 'var' / 'rebang' / 'brief-archive'
DEFAULT_STATE_DIR = ROOT / 'var' / 'rebang' / 'brief-state'
DEFAULT_LOG_PATH = ROOT / 'var' / 'rebang' / 'logs' / 'brief.jsonl'
DEFAULT_MIN_HOUR = 6
DEFAULT_TIMEOUT = 45
MIN_TIMEOUT = 5
MAX_TIMEOUT = 120
GATEWAY_BRIEF_MAX_TOKENS = 8192
GATEWAY_BRIEF_REASONING_EFFORT = 'low'
KEEP_DAYS = 7
STATE_KEEP_DAYS = 14
MAX_BLOGGER_CANDIDATES = 40
MAX_CHANNEL_CANDIDATES = 25
MAX_BLOGGER_PER_AUTHOR = 2
MAX_CHANNEL_PER_SOURCE = 2
BLOGGER_ROUND1_PER_BUCKET = 4
CHANNEL_ROUND1_PER_BUCKET = 5
BLOGGER_MIN_FLOOR = 12
CHANNEL_MIN_FLOOR = 6
SHORT_SNIPPET_MIN_CHARS = 12
CANDIDATE_WINDOW_HOURS = 36
FALLBACK_WINDOW_HOURS = 72
DAY_FILE_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})\.json$')
STATE_FILE_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})\.state\.json$')
ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
SENTENCE_SPLIT_RE = re.compile(r'[。！？\n]+')
TOPIC_ID_RE = re.compile(r'[^a-z0-9_-]+')
SNIPPET_URL_RE = re.compile(r'(?:https?://|www\.)[^\s\u3000-\u9fff\uff00-\uffef]+', re.IGNORECASE)
SNIPPET_MENTION_RE = re.compile(r'(?<![A-Za-z0-9_])@[\w.\-]+')

# 固定轮询桶顺序（涵盖全部现役平台与 5 频道；未知 ID 按字典序确定性排在末尾）
BLOGGER_BUCKET_ORDER: tuple[str, ...] = (
    'blog',
    'wechat',
    'jike',
    'weibo',
    'youtube',
    'telegram',
    'x',
)
CHANNEL_BUCKET_ORDER: tuple[str, ...] = (
    'tech-ai',
    'finance',
    'tools',
    'digital',
    'current',
)

PLATFORM_LABELS = {
    'x': 'X',
    'blog': '博客',
    'jike': '即刻',
    'weibo': '微博',
    'wechat': '公众号',
    'youtube': 'YouTube',
    'telegram': '电报',
}

SYSTEM_PROMPT = (
    '你是拾光资讯的每日简报中文编辑。用户会提供当日已通过中文公开出版闸门的订阅博主条目（bloggers）'
    '和重点频道新闻条目（channels）。请仅基于提供的候选条目生成一份精炼、克制、可读性强的中文每日简报，'
    '只输出严格合法的 JSON 对象，不要输出任何额外解释或 Markdown。\n'
    '硬性要求：\n'
    '1. 只能引用候选列表里真实存在的 item_id：groups 里的 items 只能引用 bloggers 候选的 item_id；'
    'channels 只能引用 channels 候选的 item_id；严禁编造、改写或重复任何 item_id。'
    'bloggers 里含电报平台的新闻类博主（如竹新社），其条目即使是新闻也只能放进 groups，'
    '绝不能拿来填 channels；channels 不够时宁可少选，也不要跨列表借用。\n'
    '2. 数量要求：当 bloggers 候选不少于 6 条时选 6-9 条（按 2-4 个中文主题分组放进 groups）；'
    '当 channels 候选不少于 2 条时选 2-3 条大事件补位放进 channels；总数控制在 8-12 条。'
    '若候选数量不足上述下限，则按候选实际数量尽量精选。\n'
    '3. overview 为 3-5 句流畅简体中文总览（每句以「。」结尾）；short_lead 为 1 句 30-60 字简体中文导语。\n'
    '4. 所有输出文本（short_lead、overview、主题名 name、title_zh、summary_zh）必须是简体中文，'
    '严禁出现未翻译的英文整句或大段英文（产品名、机构缩写如 AI、SQLite、GitHub 等专名可按通行习惯保留）。\n'
    '5. 平台与频道分散：bloggers 优先覆盖多个不同平台；channels 选出的 2-3 条须来自不同频道，'
    '其中时事频道最多 1 条（候选仅含 1 个频道时除外）。\n'
    '6. 同事件只选 1 条：同一新闻或同一讨论事件只选信息最完整的 1 条，其余不选。\n'
    '7. 严格忠实单条出处：每条 title_zh 与 summary_zh 只使用该条自身 title/snippet 中的事实，'
    '绝不把其他条目的事实并入当前条目造成张冠李戴；overview 只概括已选条目。\n'
    '8. 自然中文且控长：用自然克制的中文新闻编辑语言去译制腔、避开纯情绪娱乐水帖；'
    '每条 summary_zh 约 40-80 字，原文只有一句时不扩写、不编造。\n'
    '9. 输出 JSON 结构：\n'
    '{"short_lead":"...",'
    '"overview":"...",'
    '"groups":[{"id":"ai","name":"AI 与工程实践","items":[{"item_id":"...","title_zh":"...","summary_zh":"..."}]}],'
    '"channels":[{"item_id":"...","title_zh":"...","summary_zh":"..."}]}'
)


class BriefError(RuntimeError):
    """简报生成过程中的受控错误（信息严禁包含密钥）。"""

    def __init__(self, message: str, *, usage: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.usage = sanitize_usage(usage) if usage else {}


class BriefValidationError(BriefError):
    """模型输出或归档文档未通过结构、引用或中文门槛校验。"""


class _BriefGatewayFallback(Exception):
    """内部信号：网关返回 429/5xx、网络/超时或长度截断，应自动回退 DeepSeek 官方调用。"""

    def __init__(
        self,
        decision: GatewayFallbackDecision,
        error_text: str,
        *,
        usage: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(error_text)
        self.decision = decision
        self.error_text = error_text
        self.usage = sanitize_usage(usage) if usage else {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止重定向，防止 Authorization 请求头被转发至其他域名。"""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _parse_iso_date(value: Any) -> Date | None:
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        return None
    try:
        return Date.fromisoformat(value)
    except ValueError:
        return None


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return ''
    parts = urlsplit(cleaned)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return ''
    return cleaned


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.lexists(tmp_name):
            os.unlink(tmp_name)
        raise


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    _write_atomic(path, json.dumps(data, ensure_ascii=False, separators=(',', ':')))


def _claim_daily_state(state_path: Path, payload: dict[str, Any], *, force: bool = False) -> bool:
    """原子占位当日调用额度：未加 --force 时使用 O_CREAT|O_EXCL，确保每天至多调用一次模型。"""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n'
    if force:
        _write_atomic(state_path, raw)
        return True
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(str(state_path), flags, 0o600)
    except FileExistsError:
        return False
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        if os.path.lexists(state_path):
            os.unlink(state_path)
        raise
    return True


def _update_daily_state(state_path: Path, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n'
    _write_atomic(state_path, raw)


def _count_sentences(text: str) -> int:
    if not isinstance(text, str):
        return 0
    return len([seg.strip() for seg in SENTENCE_SPLIT_RE.split(text.strip()) if seg.strip()])


def _first_sentence(text: str, max_chars: int = 80) -> str:
    cleaned = ' '.join(str(text or '').split())
    if not cleaned:
        return ''
    match = re.search(r'^[^。！？\n]+[。！？]?', cleaned)
    first = match.group(0).strip() if match else cleaned
    if len(first) <= max_chars:
        return first
    return first[: max_chars - 1].rstrip('，、；： ') + '…'


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    return re.sub(r'\s+', ' ', value).strip()


def _effective_snippet_length(snippet: Any) -> int:
    """去除 URL、@提及、表情符号与空白后的有效字符数（仅检查 snippet，不看派生 title）。"""
    if not isinstance(snippet, str) or not snippet:
        return 0
    cleaned = SNIPPET_URL_RE.sub('', snippet)
    cleaned = SNIPPET_MENTION_RE.sub('', cleaned)
    count = 0
    for ch in cleaned:
        if ch.isspace():
            continue
        if unicodedata.category(ch) in ('So', 'Sk', 'Cf', 'Cc', 'Mn', 'Me'):
            continue
        count += 1
    return count


def _is_short_snippet(snippet: Any) -> bool:
    return _effective_snippet_length(snippet) < SHORT_SNIPPET_MIN_CHARS


def _record_is_short_snippet(rec: dict[str, Any]) -> bool:
    if '_short_snippet' in rec:
        return bool(rec['_short_snippet'])
    return _is_short_snippet(rec.get('snippet'))


def _count_by(records: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for rec in records:
        val = str(rec.get(key) or '')
        counts[val] = counts.get(val, 0) + 1
    return dict(sorted(counts.items()))


def _candidate_snippet(item: dict[str, Any]) -> str:
    """只从已通过中文出版闸门的公开字段提取简洁中文摘录，严禁混入未译外文。"""
    summary = _clean_text(item.get('summary'))
    if summary and public_text(summary):
        return summary[:260]
    body = str(item.get('body') or '')
    for line in body.splitlines():
        cand = _clean_text(line)
        if cand and public_text(cand):
            return cand[:260]
    for block in item.get('blocks') or []:
        if not isinstance(block, dict):
            continue
        if block.get('type') in ('p', 'h', 'quote'):
            cand = _clean_text(block.get('text'))
            if cand and public_text(cand):
                return cand[:260]
    return ''


def _candidate_title(item: dict[str, Any]) -> str:
    title = _clean_text(item.get('title'))
    if title and public_text(title):
        return title[:160]
    snippet = _candidate_snippet(item)
    if snippet:
        return _first_sentence(snippet, max_chars=72)
    return ''


def _platform_label(platform_id: str, platform_names: dict[str, str]) -> str:
    return PLATFORM_LABELS.get(platform_id) or platform_names.get(platform_id) or platform_id or '博主'


def _candidate_moment(item: dict[str, Any]) -> datetime | None:
    return _parse_time(item.get('published_at')) or _parse_time(item.get('fetched_at'))


def _build_candidate_record(
    item: dict[str, Any],
    *,
    channel_names: dict[str, str],
    platform_names: dict[str, str],
    corroborated: set[str],
) -> dict[str, Any] | None:
    if not isinstance(item, dict) or item.get('chinese_release') is not True:
        return None
    if item.get('web_body_pending') is True:
        return None
    item_id = _clean_text(item.get('id'))
    if not item_id:
        return None
    title = _candidate_title(item)
    if not title or not public_text(title):
        return None
    snippet = _candidate_snippet(item)
    if snippet and not public_text(snippet):
        snippet = ''
    short_snippet = _is_short_snippet(snippet)
    url = _safe_url(item.get('url'))
    moment = _candidate_moment(item)
    published_at = moment.astimezone(BEIJING).isoformat(timespec='seconds') if moment else ''

    kind = item.get('kind')
    if kind == 'post':
        blogger = item.get('blogger') if isinstance(item.get('blogger'), dict) else {}
        platform_id = _clean_text(blogger.get('platform'))
        author = _clean_text(blogger.get('display_name')) or _clean_text(blogger.get('handle')) or _clean_text(item.get('source_name'))
        if not author:
            return None
        return {
            'item_id': item_id,
            'source_type': 'blogger',
            'author': author,
            'platform_id': platform_id,
            'platform': _platform_label(platform_id, platform_names),
            'published_at': published_at,
            'title': title,
            'snippet': snippet or title,
            'url': url,
            '_moment': moment,
            '_short_snippet': short_snippet,
        }
    if kind == 'news':
        slug = _clean_text(item.get('channel'))
        ch_name = channel_names.get(slug) or slug or '频道'
        source_id = _clean_text(item.get('source_id'))
        source_name = _clean_text(item.get('source_name')) or source_id or ch_name
        return {
            'item_id': item_id,
            'source_type': 'channel',
            'channel': ch_name,
            'channel_slug': slug,
            'author': source_name,
            'source_id': source_id or source_name,
            'source_name': source_name,
            'platform': ch_name,
            'published_at': published_at,
            'title': title,
            'snippet': snippet or title,
            'url': url,
            'highlight': bool(item.get('highlight') or item_id in corroborated),
            '_moment': moment,
            '_short_snippet': short_snippet,
        }
    return None


def _within_window(records: list[dict[str, Any]], now: datetime, hours: int) -> list[dict[str, Any]]:
    cutoff = now - timedelta(hours=hours)
    return [r for r in records if r['_moment'] is not None and cutoff <= r['_moment'] <= now]


def _sample_round_robin(
    records: list[dict[str, Any]],
    *,
    bucket_key_fn: Callable[[dict[str, Any]], str],
    entity_key_fn: Callable[[dict[str, Any]], str],
    bucket_order: tuple[str, ...],
    max_total: int,
    round1_per_bucket: int,
    per_entity_cap: int,
    round3_floor: int,
) -> list[dict[str, Any]]:
    """确定性三轮轮询均衡采样，严格保持轮询选出顺序输出。"""
    if max_total <= 0 or not records:
        return []

    buckets: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        buckets.setdefault(bucket_key_fn(rec), []).append(rec)

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    for items in buckets.values():
        items.sort(
            key=lambda r: (
                0 if _record_is_short_snippet(r) else 1,
                1 if r.get('highlight') else 0,
                r.get('_moment') or epoch,
                r.get('item_id') or '',
            ),
            reverse=True,
        )

    known_set = set(bucket_order)
    ordered_buckets = [b for b in bucket_order if b in buckets] + sorted(
        b for b in buckets if b not in known_set
    )

    picked: list[dict[str, Any]] = []
    picked_ids: set[str] = set()
    entity_counts: dict[str, int] = {}
    round1_counts: dict[str, int] = {b: 0 for b in ordered_buckets}

    def pick_from_bucket(bucket: str, *, enforce_entity_cap: bool) -> bool:
        for rec in buckets[bucket]:
            iid = rec['item_id']
            if iid in picked_ids:
                continue
            ekey = entity_key_fn(rec)
            if enforce_entity_cap and entity_counts.get(ekey, 0) >= per_entity_cap:
                continue
            picked.append(rec)
            picked_ids.add(iid)
            entity_counts[ekey] = entity_counts.get(ekey, 0) + 1
            return True
        return False

    # 第 1 轮：按固定桶顺序轮询各取 1 条（遵循单账号/单源封顶与单桶配额，空桶跳过）
    while len(picked) < max_total:
        progressed = False
        for bucket in ordered_buckets:
            if len(picked) >= max_total:
                break
            if round1_counts[bucket] >= round1_per_bucket:
                continue
            if pick_from_bucket(bucket, enforce_entity_cap=True):
                round1_counts[bucket] += 1
                progressed = True
        if not progressed:
            break

    # 第 2 轮：在单账号/单源封顶内按固定桶顺序继续轮询补齐至上限
    while len(picked) < max_total:
        progressed = False
        for bucket in ordered_buckets:
            if len(picked) >= max_total:
                break
            if pick_from_bucket(bucket, enforce_entity_cap=True):
                progressed = True
        if not progressed:
            break

    # 第 3 轮（仅保底防过稀）：仅当低于保底下限时放开单账号/单源封顶，补到下限即止
    floor_target = min(round3_floor, max_total)
    while len(picked) < floor_target:
        progressed = False
        for bucket in ordered_buckets:
            if len(picked) >= floor_target:
                break
            if pick_from_bucket(bucket, enforce_entity_cap=False):
                progressed = True
        if not progressed:
            break

    return picked


def select_candidates(
    in_dir: Path | str,
    *,
    now: datetime | None = None,
    use_fixture: bool = False,
    window_hours: int = CANDIDATE_WINDOW_HOURS,
    fallback_window_hours: int = FALLBACK_WINDOW_HOURS,
    max_bloggers: int = MAX_BLOGGER_CANDIDATES,
    max_channels: int = MAX_CHANNEL_CANDIDATES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """通过现行统一中文公开出版闸门筛选当日简报候选池。

    返回 (blogger_candidates, channel_candidates, stats)。
    """
    from rebang.site import builder as site_builder

    now_bj = (now or datetime.now(timezone.utc)).astimezone(BEIJING)
    envelopes, _, report = site_builder.load_inputs(in_dir, use_fixture=use_fixture)
    if report.get('fallback_fixture') and not use_fixture:
        return [], [], {'reason': 'no_inputs', 'raw_items': 0, 'public_items': 0}

    disputed_news: set[str] = set()
    unverified_news: set[str] = set()
    public_by_id: dict[str, dict[str, Any]] = {}
    merged = site_builder.merge_items(
        envelopes,
        report,
        disputed_news=disputed_news,
        unverified_news=unverified_news,
        public_by_id=public_by_id,
    )
    public_items = [public_by_id[item['id']] for item in merged if item['id'] in public_by_id]
    eligible_news_ids = {item['id'] for item in public_items if item.get('kind') == 'news'}
    legacy_source = schema.load_channels()['highlights']['source_id']
    ineligible = disputed_news | unverified_news
    corroborated = corroborated_ids(
        (i for i in merged if i['id'] in eligible_news_ids and i['source_id'] != legacy_source and i['id'] not in ineligible),
        now_bj,
        _parse_time,
    )

    channel_names = {c['slug']: c['name'] for c in schema.load_channels()['channels']}
    platform_names = {p['id']: p['name'] for p in schema.load_bloggers()['platforms']}

    all_bloggers: list[dict[str, Any]] = []
    all_channels: list[dict[str, Any]] = []
    for item in public_items:
        rec = _build_candidate_record(
            item,
            channel_names=channel_names,
            platform_names=platform_names,
            corroborated=corroborated,
        )
        if rec is None:
            continue
        if rec['source_type'] == 'blogger':
            all_bloggers.append(rec)
        else:
            all_channels.append(rec)

    bloggers = _within_window(all_bloggers, now_bj, window_hours)
    if len(bloggers) < 6 and fallback_window_hours > window_hours:
        bloggers = _within_window(all_bloggers, now_bj, fallback_window_hours)

    channels = _within_window(all_channels, now_bj, window_hours)
    if len(channels) < 2 and fallback_window_hours > window_hours:
        channels = _within_window(all_channels, now_bj, fallback_window_hours)

    # 博主与频道均采用确定性三轮轮询均衡采样，严格保持轮询输出序
    picked_bloggers = _sample_round_robin(
        bloggers,
        bucket_key_fn=lambda r: r.get('platform_id') or '',
        entity_key_fn=lambda r: f"{r.get('platform_id', '')}:{r.get('author', '')}",
        bucket_order=BLOGGER_BUCKET_ORDER,
        max_total=max_bloggers,
        round1_per_bucket=BLOGGER_ROUND1_PER_BUCKET,
        per_entity_cap=MAX_BLOGGER_PER_AUTHOR,
        round3_floor=BLOGGER_MIN_FLOOR,
    )

    picked_channels = _sample_round_robin(
        channels,
        bucket_key_fn=lambda r: r.get('channel_slug') or '',
        entity_key_fn=lambda r: r.get('source_id') or r.get('source_name') or r.get('author') or '',
        bucket_order=CHANNEL_BUCKET_ORDER,
        max_total=max_channels,
        round1_per_bucket=CHANNEL_ROUND1_PER_BUCKET,
        per_entity_cap=MAX_CHANNEL_PER_SOURCE,
        round3_floor=CHANNEL_MIN_FLOOR,
    )

    # 清理内部排序字段
    for rec in picked_bloggers + picked_channels:
        rec.pop('_moment', None)
        rec.pop('_short_snippet', None)

    stats = {
        'raw_items': len(merged),
        'public_items': len(public_items),
        'blogger_candidates': len(picked_bloggers),
        'channel_candidates': len(picked_channels),
        'blogger_platform_counts': _count_by(picked_bloggers, 'platform_id'),
        'channel_slug_counts': _count_by(picked_channels, 'channel_slug'),
    }
    return picked_bloggers, picked_channels, stats


def _extract_json_object(content: Any) -> dict[str, Any]:
    if isinstance(content, dict):
        return content
    if not isinstance(content, str) or not content.strip():
        raise BriefValidationError('empty model reply')
    text = content.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise BriefValidationError(f'invalid json reply: {exc}') from None
    if not isinstance(parsed, dict):
        raise BriefValidationError('model reply must be a JSON object')
    return parsed


def _build_user_payload(
    today: str,
    blogger_candidates: list[dict[str, Any]],
    channel_candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        'date': today,
        'target': {
            'blogger_min': 6 if len(blogger_candidates) >= 6 else min(1, len(blogger_candidates)),
            'blogger_max': min(9, len(blogger_candidates)),
            'channel_min': 2 if len(channel_candidates) >= 2 else min(1, len(channel_candidates)),
            'channel_max': min(3, len(channel_candidates)),
        },
        'bloggers': [
            {
                'item_id': c['item_id'],
                'author': c['author'],
                'platform': c['platform'],
                'published_at': c['published_at'],
                'title': c['title'],
                'snippet': c['snippet'],
            }
            for c in blogger_candidates
        ],
        'channels': [
            {
                'item_id': c['item_id'],
                'channel': c['channel'],
                'source_name': c['source_name'],
                'highlight': bool(c.get('highlight')),
                'published_at': c['published_at'],
                'title': c['title'],
                'snippet': c['snippet'],
            }
            for c in channel_candidates
        ],
    }


def _parse_brief_chat_reply(reply: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    usage = sanitize_usage(reply.get('usage') if isinstance(reply, dict) else None)
    try:
        choice = reply['choices'][0]
        finish = choice.get('finish_reason')
        if finish not in (None, 'stop'):
            raise BriefError(f'finish {sanitize_finish_reason(finish)}', usage=usage)
        content = choice['message'].get('content')
    except BriefError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise BriefError(f'bad reply {type(exc).__name__}', usage=usage) from None
    try:
        return _extract_json_object(content), usage
    except BriefValidationError as exc:
        raise BriefValidationError(str(exc), usage=usage) from None


def call_deepseek_flash(
    payload: dict[str, Any],
    *,
    url: str,
    model: str,
    api_key: str,
    timeout: int = DEFAULT_TIMEOUT,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """调用 DeepSeek Flash（OpenAI 兼容接口），强制 HTTPS、禁重定向、严禁打印密钥。"""
    if model != MODEL:
        raise BriefError(f'model must be exact {MODEL}')
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except Exception:  # noqa: BLE001
        raise BriefError('brief api url must be https') from None
    if parts.scheme != 'https' or not hostname:
        raise BriefError('brief api url must be https')
    if not api_key:
        raise BriefError('api key env not set')
    bounded_timeout = max(MIN_TIMEOUT, min(MAX_TIMEOUT, int(timeout)))
    body = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': SYSTEM_PROMPT},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ],
        'response_format': {'type': 'json_object'},
        'thinking': {'type': 'disabled'},
        'temperature': 0.2,
        'max_tokens': 4096,
        'stream': False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + api_key,
        },
    )
    try:
        with OPENER.open(req, timeout=bounded_timeout) as resp:
            raw_bytes = resp.read(2 * 1024 * 1024)
            reply = json.loads(raw_bytes.decode('utf-8'))
    except urllib.error.HTTPError as exc:
        raise BriefError(f'http {exc.code}') from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise BriefError('timeout') from None
        raise BriefError(f'network {type(exc).__name__}') from None
    except TimeoutError:
        raise BriefError('timeout') from None
    except Exception as exc:  # noqa: BLE001
        raise BriefError(f'network {type(exc).__name__}') from None

    return _parse_brief_chat_reply(reply)


def call_gateway_brief(
    payload: dict[str, Any],
    *,
    config: GatewayConfig,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """调用 DO 统一 Gemini 网关生成每日简报（禁代理、禁重定向、0 重试、严禁发送 thinking 字段）。"""
    bounded_timeout = max(MIN_TIMEOUT, min(MAX_TIMEOUT, int(timeout)))
    body = strip_deepseek_only_fields({
        'model': config.model,
        'messages': [
            {'role': 'system', 'content': SYSTEM_PROMPT},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ],
        'response_format': {'type': 'json_object'},
        'reasoning_effort': GATEWAY_BRIEF_REASONING_EFFORT,
        'temperature': 0.2,
        'max_tokens': GATEWAY_BRIEF_MAX_TOKENS,
        'stream': False,
    })
    req = urllib.request.Request(
        config.url,
        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + config.token,
        },
    )
    active_opener = opener if opener is not None else opener_for_gateway(config)
    try:
        with active_opener.open(req, timeout=bounded_timeout) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    except GatewayRedirectError:
        raise BriefError('redirect forbidden') from None
    except urllib.error.HTTPError as exc:
        decision = classify_gateway_http_error(exc)
        if decision.should_fallback:
            raise _BriefGatewayFallback(decision, f'http {exc.code}') from None
        raise BriefError(f'http {exc.code}') from None
    except Exception as exc:  # noqa: BLE001
        decision = classify_gateway_transport_error(exc)
        if decision.should_fallback:
            raise _BriefGatewayFallback(decision, decision.reason) from None
        raise BriefError(f'network {type(exc).__name__}') from None

    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        raise BriefError('reply too large')
    try:
        reply = json.loads(raw_bytes.decode('utf-8'))
    except Exception as exc:  # noqa: BLE001
        raise BriefError(f'bad reply {type(exc).__name__}') from None
    try:
        return _parse_brief_chat_reply(reply)
    except BriefError as exc:
        if str(exc) == 'finish length':
            decision = GatewayFallbackDecision(
                should_fallback=True,
                reason='finish_length',
                http_status=200,
            )
            raise _BriefGatewayFallback(decision, 'finish length', usage=exc.usage) from None
        raise


def validate_model_output(
    raw: Any,
    blogger_candidates: list[dict[str, Any]],
    channel_candidates: list[dict[str, Any]],
    *,
    date_str: str,
    generated_at: str,
    model: str = MODEL,
    dropped: list[str] | None = None,
) -> dict[str, Any]:
    """严格校验模型输出并回填候选池权威元数据，杜绝幻觉 ID、外链篡改与未译外文泄露。

    两类确定性宽容口径（均在逐条完成 ID/去重/中文闸门校验后生效）：
    1. 错位丢弃：条目真实存在于候选池、只是被放错栏位（博主条目放进 channels，
       或频道条目放进 groups）时，只丢弃这一条并记入 ``dropped``，不整份作废；
    2. 尾序截断：有效博主数超出 ``max_blogger`` 或有效频道数超出 ``max_channel`` 时，
       按原顺序保留前上限条、移除被截空的分组，并将截断条目 ID 记入 ``dropped``。
    丢弃或截断后仍须满足原有名额下限与总条数校验；幻觉 ID、重复 ID、中文闸门不过仍整份拒绝。
    """
    if dropped is None:
        dropped = []
    parsed = _extract_json_object(raw)
    blogger_map = {c['item_id']: c for c in blogger_candidates}
    channel_map = {c['item_id']: c for c in channel_candidates}

    overview = _clean_text(parsed.get('overview'))
    if not overview or not public_text(overview):
        raise BriefValidationError('overview missing or failed chinese gate')
    sentence_count = _count_sentences(overview)
    if not (3 <= sentence_count <= 5):
        raise BriefValidationError(f'overview must contain 3-5 sentences, got {sentence_count}')

    raw_lead = parsed.get('short_lead')
    if raw_lead is not None and _clean_text(raw_lead):
        short_lead = _clean_text(raw_lead)
        if not public_text(short_lead):
            raise BriefValidationError('short_lead failed chinese gate')
    else:
        short_lead = _first_sentence(overview, max_chars=72)
        if not short_lead or not public_text(short_lead):
            raise BriefValidationError('short_lead derivation failed')

    raw_groups = parsed.get('groups')
    if not isinstance(raw_groups, list):
        raise BriefValidationError('groups must be a list')

    seen_ids: set[str] = set()
    seen_group_ids: set[str] = set()
    groups: list[dict[str, Any]] = []
    blogger_count = 0

    for idx, grp in enumerate(raw_groups, 1):
        if not isinstance(grp, dict):
            raise BriefValidationError('group entry must be an object')
        name = _clean_text(grp.get('name'))
        if not name or not public_text(name):
            raise BriefValidationError(f'group[{idx}] name failed chinese gate')
        slug = TOPIC_ID_RE.sub('', str(grp.get('id') or '').lower()).strip('_-') or f'g{idx}'
        if slug in seen_group_ids:
            slug = f'{slug}-{idx}'
        seen_group_ids.add(slug)

        raw_items = grp.get('items')
        if not isinstance(raw_items, list) or not raw_items:
            raise BriefValidationError(f'group[{idx}] items must be a non-empty list')
        group_items: list[dict[str, Any]] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                raise BriefValidationError('blogger item must be an object')
            item_id = _clean_text(entry.get('item_id'))
            if item_id in channel_map and item_id not in blogger_map:
                dropped.append(item_id)
                continue
            if not item_id or item_id not in blogger_map:
                raise BriefValidationError(f'unknown or non-blogger item_id: {item_id!r}')
            if item_id in seen_ids:
                raise BriefValidationError(f'duplicate item_id: {item_id!r}')
            title_zh = _clean_text(entry.get('title_zh'))
            summary_zh = _clean_text(entry.get('summary_zh'))
            if not title_zh or not public_text(title_zh):
                raise BriefValidationError(f'blogger title_zh failed chinese gate: {item_id}')
            if not summary_zh or not public_text(summary_zh):
                raise BriefValidationError(f'blogger summary_zh failed chinese gate: {item_id}')
            seen_ids.add(item_id)
            cand = blogger_map[item_id]
            group_items.append({
                'item_id': item_id,
                'source_type': 'blogger',
                'author': cand['author'],
                'platform': cand['platform'],
                'platform_id': cand.get('platform_id', ''),
                'published_at': cand.get('published_at', ''),
                'title_zh': title_zh,
                'summary_zh': summary_zh,
                'url': cand.get('url', ''),
            })
            blogger_count += 1
        if group_items:
            groups.append({'id': slug, 'name': name, 'items': group_items})

    raw_channels = parsed.get('channels')
    if not isinstance(raw_channels, list):
        raise BriefValidationError('channels must be a list')

    channels: list[dict[str, Any]] = []
    for entry in raw_channels:
        if not isinstance(entry, dict):
            raise BriefValidationError('channel item must be an object')
        item_id = _clean_text(entry.get('item_id'))
        if item_id in blogger_map and item_id not in channel_map:
            dropped.append(item_id)
            continue
        if not item_id or item_id not in channel_map:
            raise BriefValidationError(f'unknown or non-channel item_id: {item_id!r}')
        if item_id in seen_ids:
            raise BriefValidationError(f'duplicate item_id: {item_id!r}')
        title_zh = _clean_text(entry.get('title_zh'))
        summary_zh = _clean_text(entry.get('summary_zh'))
        if not title_zh or not public_text(title_zh):
            raise BriefValidationError(f'channel title_zh failed chinese gate: {item_id}')
        if not summary_zh or not public_text(summary_zh):
            raise BriefValidationError(f'channel summary_zh failed chinese gate: {item_id}')
        seen_ids.add(item_id)
        cand = channel_map[item_id]
        channels.append({
            'item_id': item_id,
            'source_type': 'channel',
            'channel': cand['channel'],
            'channel_slug': cand.get('channel_slug', ''),
            'author': cand['author'],
            'source_name': cand['source_name'],
            'platform': cand['platform'],
            'published_at': cand.get('published_at', ''),
            'title_zh': title_zh,
            'summary_zh': summary_zh,
            'url': cand.get('url', ''),
        })

    min_blogger = 6 if len(blogger_map) >= 6 else (1 if blogger_map else 0)
    max_blogger = min(9, len(blogger_map))
    if blogger_count > max_blogger:
        remaining = max_blogger
        trimmed_groups: list[dict[str, Any]] = []
        for grp in groups:
            items = grp['items']
            if remaining <= 0:
                dropped.extend(it['item_id'] for it in items)
                continue
            kept = items[:remaining]
            overflow = items[remaining:]
            if overflow:
                dropped.extend(it['item_id'] for it in overflow)
            if kept:
                trimmed_groups.append({**grp, 'items': kept})
                remaining -= len(kept)
        groups = trimmed_groups
        blogger_count = sum(len(g['items']) for g in groups)

    channel_count = len(channels)
    min_channel = 2 if len(channel_map) >= 2 else (1 if channel_map else 0)
    max_channel = min(3, len(channel_map))
    if channel_count > max_channel:
        dropped.extend(it['item_id'] for it in channels[max_channel:])
        channels = channels[:max_channel]
        channel_count = len(channels)

    total_count = blogger_count + channel_count

    if not (min_blogger <= blogger_count <= max_blogger):
        raise BriefValidationError(f'blogger count {blogger_count} outside [{min_blogger}, {max_blogger}]')

    if not (min_channel <= channel_count <= max_channel):
        raise BriefValidationError(f'channel count {channel_count} outside [{min_channel}, {max_channel}]')

    if len(blogger_map) >= 6 and len(channel_map) >= 2 and not (8 <= total_count <= 12):
        raise BriefValidationError(f'total item count {total_count} outside [8, 12]')
    if total_count < 1:
        raise BriefValidationError('brief must contain at least 1 item')

    total_chars = len(overview) + sum(
        len(it['title_zh']) + len(it['summary_zh'])
        for it in [x for g in groups for x in g['items']] + channels
    )
    read_minutes = max(1, min(5, round(total_chars / 450) or 1))

    doc = {
        'schema': BRIEF_SCHEMA,
        'date': date_str,
        'timezone': 'Asia/Shanghai',
        'generated_at': generated_at,
        'model': model,
        'read_minutes': read_minutes,
        'short_lead': short_lead,
        'overview': overview,
        'groups': groups,
        'channels': channels,
    }
    return validate_brief_document(doc, expected_date=date_str)


def _validate_brief_item(item: Any, expected_type: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise BriefValidationError('brief item must be an object')
    item_id = _clean_text(item.get('item_id'))
    source_type = _clean_text(item.get('source_type'))
    author = _clean_text(item.get('author'))
    platform = _clean_text(item.get('platform'))
    title_zh = _clean_text(item.get('title_zh'))
    summary_zh = _clean_text(item.get('summary_zh'))
    raw_url = item.get('url') or ''
    url = _safe_url(raw_url) if raw_url else ''
    if raw_url and not url:
        raise BriefValidationError(f'unsafe url in brief item: {item_id}')
    if not item_id or source_type != expected_type or not author or not platform:
        raise BriefValidationError(f'missing required fields in brief item: {item_id!r}')
    if not title_zh or not public_text(title_zh):
        raise BriefValidationError(f'item title_zh failed chinese gate: {item_id}')
    if not summary_zh or not public_text(summary_zh):
        raise BriefValidationError(f'item summary_zh failed chinese gate: {item_id}')
    cleaned = {
        'item_id': item_id,
        'source_type': source_type,
        'author': author,
        'platform': platform,
        'published_at': _clean_text(item.get('published_at')),
        'title_zh': title_zh,
        'summary_zh': summary_zh,
        'url': url,
    }
    if expected_type == 'blogger':
        cleaned['platform_id'] = _clean_text(item.get('platform_id'))
    else:
        cleaned['channel'] = _clean_text(item.get('channel')) or platform
        cleaned['channel_slug'] = _clean_text(item.get('channel_slug'))
        cleaned['source_name'] = _clean_text(item.get('source_name')) or author
    return cleaned


def validate_brief_document(doc: Any, *, expected_date: str | None = None) -> dict[str, Any]:
    """校验待落盘或待建站的简报文档，防止坏档或未译英文内容进入静态站。"""
    if not isinstance(doc, dict):
        raise BriefValidationError('brief document must be an object')
    if doc.get('schema') != BRIEF_SCHEMA:
        raise BriefValidationError('invalid brief schema')
    date_str = _clean_text(doc.get('date'))
    if _parse_iso_date(date_str) is None:
        raise BriefValidationError('invalid brief date')
    if expected_date is not None and date_str != expected_date:
        raise BriefValidationError(f'brief date {date_str} != expected {expected_date}')
    generated_at = _clean_text(doc.get('generated_at'))
    if _parse_time(generated_at) is None:
        raise BriefValidationError('invalid generated_at timestamp')
    overview = _clean_text(doc.get('overview'))
    if not overview or not public_text(overview):
        raise BriefValidationError('overview failed chinese gate')
    if not (3 <= _count_sentences(overview) <= 5):
        raise BriefValidationError('overview sentence count outside 3-5')
    short_lead = _clean_text(doc.get('short_lead'))
    if not short_lead or not public_text(short_lead):
        raise BriefValidationError('short_lead failed chinese gate')

    raw_groups = doc.get('groups')
    raw_channels = doc.get('channels')
    if not isinstance(raw_groups, list) or not isinstance(raw_channels, list):
        raise BriefValidationError('groups and channels must be lists')

    seen_ids: set[str] = set()
    groups: list[dict[str, Any]] = []
    for idx, grp in enumerate(raw_groups, 1):
        if not isinstance(grp, dict):
            raise BriefValidationError('group must be an object')
        name = _clean_text(grp.get('name'))
        if not name or not public_text(name):
            raise BriefValidationError(f'group[{idx}] name failed chinese gate')
        gid = TOPIC_ID_RE.sub('', str(grp.get('id') or '').lower()).strip('_-') or f'g{idx}'
        raw_items = grp.get('items')
        if not isinstance(raw_items, list) or not raw_items:
            raise BriefValidationError(f'group[{idx}] items empty')
        items = []
        for entry in raw_items:
            cleaned = _validate_brief_item(entry, 'blogger')
            if cleaned['item_id'] in seen_ids:
                raise BriefValidationError(f'duplicate item_id: {cleaned["item_id"]}')
            seen_ids.add(cleaned['item_id'])
            items.append(cleaned)
        groups.append({'id': gid, 'name': name, 'items': items})

    channels: list[dict[str, Any]] = []
    for entry in raw_channels:
        cleaned = _validate_brief_item(entry, 'channel')
        if cleaned['item_id'] in seen_ids:
            raise BriefValidationError(f'duplicate item_id: {cleaned["item_id"]}')
        seen_ids.add(cleaned['item_id'])
        channels.append(cleaned)

    if not seen_ids:
        raise BriefValidationError('brief document contains no items')

    read_minutes = doc.get('read_minutes')
    if not isinstance(read_minutes, int) or not (1 <= read_minutes <= 15):
        read_minutes = 2

    return {
        'schema': BRIEF_SCHEMA,
        'date': date_str,
        'timezone': 'Asia/Shanghai',
        'generated_at': generated_at,
        'model': _clean_text(doc.get('model')) or MODEL,
        'read_minutes': read_minutes,
        'short_lead': short_lead,
        'overview': overview,
        'groups': groups,
        'channels': channels,
    }


def _window_dates(today: str, keep_days: int = KEEP_DAYS) -> list[str]:
    base = _parse_iso_date(today)
    if base is None:
        return []
    return [(base - timedelta(days=offset)).isoformat() for offset in range(max(1, keep_days))]


def prune_archive(archive_dir: Path | str, today: str, *, keep_days: int = KEEP_DAYS) -> list[str]:
    """清理早于最近 keep_days 滚动窗口的归档文件，返回已清理的文件名列表。"""
    directory = Path(archive_dir)
    if not directory.is_dir():
        return []
    window = _window_dates(today, keep_days)
    if not window:
        return []
    oldest = window[-1]
    removed: list[str] = []
    for path in sorted(directory.iterdir()):
        match = DAY_FILE_RE.match(path.name)
        if not match or not path.is_file():
            continue
        if match.group(1) < oldest:
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return removed


def _prune_states(state_dir: Path, today: str, *, keep_days: int = STATE_KEEP_DAYS) -> None:
    if not state_dir.is_dir():
        return
    base = _parse_iso_date(today)
    if base is None:
        return
    oldest = (base - timedelta(days=keep_days - 1)).isoformat()
    for path in sorted(state_dir.iterdir()):
        match = STATE_FILE_RE.match(path.name)
        if match and path.is_file() and match.group(1) < oldest:
            try:
                path.unlink()
            except OSError:
                pass


def load_archive_days(
    archive_dir: Path | str | None,
    *,
    today: str,
    keep_days: int = KEEP_DAYS,
) -> list[tuple[str, dict[str, Any]]]:
    """加载最近 keep_days 窗口内通过严格校验的简报归档 [(date, doc)]（新→旧）。"""
    if not archive_dir:
        return []
    directory = Path(archive_dir)
    if not directory.is_dir():
        return []
    days: list[tuple[str, dict[str, Any]]] = []
    for day in _window_dates(today, keep_days):
        path = directory / f'{day}.json'
        if not path.is_file() or path.is_symlink():
            continue
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            doc = validate_brief_document(raw, expected_date=day)
        except (OSError, ValueError, BriefError):
            continue
        days.append((day, doc))
    return days


def _brief_meta(doc: dict[str, Any]) -> dict[str, Any]:
    blogger_count = sum(len(g['items']) for g in doc['groups'])
    channel_count = len(doc['channels'])
    return {
        'date': doc['date'],
        'generated_at': doc['generated_at'],
        'short_lead': doc['short_lead'],
        'blogger_count': blogger_count,
        'channel_count': channel_count,
        'read_minutes': doc['read_minutes'],
    }


def write_brief_site_data(
    data_dir: Path | str,
    archive_dir: Path | str | None,
    *,
    today: str,
    keep_days: int = KEEP_DAYS,
) -> dict[str, Any]:
    """写出静态站 data/brief/index.json 与近 7 天合法的 data/brief/YYYY-MM-DD.json。"""
    out = Path(data_dir) / 'brief'
    loaded = load_archive_days(archive_dir, today=today, keep_days=keep_days)
    by_day = dict(loaded)
    for day, doc in loaded:
        _write_json_atomic(out / f'{day}.json', doc)

    dates_list = []
    for day in _window_dates(today, keep_days):
        doc = by_day.get(day)
        if doc is not None:
            dates_list.append({'has_data': True, **_brief_meta(doc)})
        else:
            dates_list.append({'date': day, 'has_data': False})

    latest_doc = loaded[0][1] if loaded else None
    latest_date = latest_doc['date'] if latest_doc else None
    degraded = bool(latest_date is not None and latest_date != today)
    index_payload = {
        'schema': BRIEF_INDEX_SCHEMA,
        'timezone': 'Asia/Shanghai',
        'today': today,
        'latest_date': latest_date,
        'degraded': degraded,
        'dates': dates_list,
        'latest': _brief_meta(latest_doc) if latest_doc else None,
    }
    _write_json_atomic(out / 'index.json', index_payload)
    return {'days': [d for d, _ in loaded], 'latest_date': latest_date, 'degraded': degraded}


def _append_log(log_path: Path | str | None, record: dict[str, Any]) -> None:
    if not log_path:
        return
    try:
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


def _resolve_api_config(env: dict[str, str] | None = None) -> tuple[str, str, str]:
    environ = os.environ if env is None else env
    url = environ.get('REBANG_BRIEF_URL') or environ.get('REBANG_TRANSLATE_URL') or DEFAULT_URL
    model = environ.get('REBANG_BRIEF_MODEL') or environ.get('REBANG_TRANSLATE_MODEL') or MODEL
    key_env = environ.get('REBANG_BRIEF_KEY_ENV') or environ.get('REBANG_TRANSLATE_KEY_ENV') or DEFAULT_KEY_ENV
    api_key = environ.get(key_env, '')
    return url, model, api_key


def generate_brief(
    *,
    in_dir: Path | str,
    archive_dir: Path | str = DEFAULT_ARCHIVE_DIR,
    state_dir: Path | str = DEFAULT_STATE_DIR,
    log_path: Path | str | None = DEFAULT_LOG_PATH,
    now: datetime | None = None,
    min_hour: int = DEFAULT_MIN_HOUR,
    timeout: int = DEFAULT_TIMEOUT,
    keep_days: int = KEEP_DAYS,
    force: bool = False,
    use_fixture: bool = False,
    env: dict[str, str] | None = None,
    caller: Callable[[dict[str, Any], int], tuple[Any, dict[str, Any]]] | None = None,
    allow_loopback: bool = False,
) -> dict[str, Any]:
    """执行一次每日简报生成（幂等、带锁、安全降级，不抛出未捕获异常阻塞调用方）。"""
    t0 = time.monotonic()
    now_bj = (now or datetime.now(timezone.utc)).astimezone(BEIJING)
    today = now_bj.date().isoformat()
    archive = Path(archive_dir)
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)

    def finish(status: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
        result = {
            'date': today,
            'status': status,
            'reason': reason,
            'model': extra.pop('model', MODEL),
            'elapsed_ms': int((time.monotonic() - t0) * 1000),
            'at': now_bj.isoformat(timespec='seconds'),
            **extra,
        }
        _append_log(log_path, result)
        return result

    lock_file = (state / '.brief.lock').open('a', encoding='utf-8')
    try:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return finish('skipped', 'lock_busy')

        if not force and now_bj.hour < min_hour:
            return finish('skipped', 'before_window')

        day_path = archive / f'{today}.json'
        if not force and day_path.is_file() and not day_path.is_symlink():
            try:
                cached = validate_brief_document(json.loads(day_path.read_text(encoding='utf-8')), expected_date=today)
                return finish('cached', 'already_generated', **_brief_meta(cached))
            except (OSError, ValueError, BriefError):
                pass

        state_path = state / f'{today}.state.json'
        if not force and os.path.lexists(state_path):
            return finish('skipped', 'already_attempted')

        url, model, api_key = _resolve_api_config(env)
        if model != MODEL:
            return finish('degraded', 'invalid_model')
        gw_config: GatewayConfig | None = None
        if caller is None:
            try:
                gw_config = resolve_gateway_config(
                    env,
                    model_env=ENV_GATEWAY_BRIEF_MODEL,
                    default_model=DEFAULT_BRIEF_MODEL,
                    allow_loopback=allow_loopback,
                )
            except GatewayConfigError as exc:
                return finish('degraded', exc.code)
            try:
                parts = urlsplit(url)
                hostname = parts.hostname
            except Exception:  # noqa: BLE001
                return finish('degraded', 'invalid_url')
            if (gw_config is None or api_key) and (parts.scheme != 'https' or not hostname):
                return finish('degraded', 'invalid_url')
            if gw_config is None and not api_key:
                return finish('degraded', 'api_key_missing')

        try:
            bloggers, channels, cand_stats = select_candidates(in_dir, now=now_bj, use_fixture=use_fixture)
        except Exception as exc:  # noqa: BLE001
            return finish('degraded', f'candidate_error:{type(exc).__name__}')

        if not bloggers and not channels:
            skip_extra = {k: v for k, v in cand_stats.items() if k != 'reason'}
            return finish('skipped', cand_stats.get('reason') or 'no_candidates', **skip_extra)

        claimed = _claim_daily_state(
            state_path,
            {'date': today, 'status': 'claimed', 'claimed_at': now_bj.isoformat(timespec='seconds')},
            force=force,
        )
        if not claimed:
            return finish('skipped', 'already_attempted')

        payload = _build_user_payload(today, bloggers, channels)
        usage: dict[str, Any] = {}
        dropped: list[str] = []
        used_model = model
        provider_extra: dict[str, Any] = {}
        try:
            if caller is not None:
                raw_reply, usage = caller(payload, max(MIN_TIMEOUT, min(MAX_TIMEOUT, int(timeout))))
            elif gw_config is not None:
                used_model = gw_config.model
                provider_extra = {'model': gw_config.model, 'provider': 'ai-gateway'}
                try:
                    raw_reply, usage = call_gateway_brief(payload, config=gw_config, timeout=timeout)
                except _BriefGatewayFallback as fb:
                    fallback_event = format_fallback_event(
                        component='brief',
                        gateway_model=gw_config.model,
                        fallback_model=model,
                        decision=fb.decision,
                        fallback_available=bool(api_key),
                    )
                    print(json.dumps(fallback_event, ensure_ascii=False), file=sys.stderr)
                    if not api_key:
                        provider_extra = {
                            'model': gw_config.model,
                            'provider': 'ai-gateway',
                            'gateway_fallback': fallback_event,
                        }
                        raise BriefError(fb.error_text, usage=fb.usage) from None
                    provider_extra = {
                        'model': model,
                        'provider': 'deepseek-fallback',
                        'gateway_model': gw_config.model,
                        'gateway_fallback': fallback_event,
                    }
                    used_model = model
                    raw_reply, usage = call_deepseek_flash(payload, url=url, model=model, api_key=api_key, timeout=timeout)
            else:
                raw_reply, usage = call_deepseek_flash(payload, url=url, model=model, api_key=api_key, timeout=timeout)
            doc = validate_model_output(
                raw_reply,
                bloggers,
                channels,
                date_str=today,
                generated_at=now_bj.isoformat(timespec='seconds'),
                model=used_model,
                dropped=dropped,
            )
            _write_json_atomic(day_path, doc)
            removed = prune_archive(archive, today, keep_days=keep_days)
            _prune_states(state, today)
            _update_daily_state(
                state_path,
                {
                    'date': today,
                    'status': 'completed',
                    'completed_at': now_bj.isoformat(timespec='seconds'),
                    'blogger_count': sum(len(g['items']) for g in doc['groups']),
                    'channel_count': len(doc['channels']),
                },
            )
            return finish(
                'ok',
                None,
                **_brief_meta(doc),
                pruned=removed,
                dropped_misplaced=dropped,
                usage=sanitize_usage(usage),
                selected_blogger_platforms=_count_by(
                    [it for g in doc['groups'] for it in g['items']],
                    'platform_id',
                ),
                selected_channel_slugs=_count_by(doc['channels'], 'channel_slug'),
                **provider_extra,
                **cand_stats,
            )
        except Exception as exc:  # noqa: BLE001
            if not usage and isinstance(exc, BriefError) and exc.usage:
                usage = exc.usage
            reason = str(exc) if isinstance(exc, BriefError) else f'{type(exc).__name__}'
            _update_daily_state(
                state_path,
                {
                    'date': today,
                    'status': 'failed',
                    'failed_at': now_bj.isoformat(timespec='seconds'),
                    'reason': reason,
                },
            )
            return finish(
                'degraded',
                reason,
                dropped_misplaced=dropped,
                usage=sanitize_usage(usage),
                **provider_extra,
                **cand_stats,
            )
    finally:
        lock_file.close()
