#!/usr/bin/env python3
"""独立合成 A/B 翻译提示词评估脚本（item:692 波次 2 · PR-1）。

用途：
- 仅使用内置的 10 段 100% 合成英文样本（覆盖标题、摘要、长正文、单正文块、评论 5 类体裁），
  对比 origin/main 旧版 SYSTEM 提示词与 tools.translate_deepseek.SYSTEM 新版提示词。
- 严格遵循公共规矩 v3.8 小额 DeepSeek API 试跑安全红线：
  1. 硬锁官方域名 https://api.deepseek.com/chat/completions，忽略一切环境变量/参数覆盖；
  2. 显式禁止 HTTP 重定向（301/302/303/307/308 一律抛错）并禁用环境代理；
  3. 0 自动重试（任何 HTTP/网络/解析异常立即中止）；
  4. 固定模型 deepseek-flash、单请求 max_tokens <= 4096、总 token <= 30,000、总估算费用 <= ¥2.0；
  5. 零密钥泄漏（仅 --run-live 读取 DEEPSEEK_API_KEY，严禁出现在 stdout/stderr/异常/输出文件中）；
  6. 零生产写入（绝不触碰仓库文件、tg.db、cache.json、translations.json、requests.sqlite3 或待译队列）。

用法：
  python3 tools/eval_translate_prompt_ab.py --dry-run
  python3 tools/eval_translate_prompt_ab.py --run-live --out /tmp/eval-692-ab.json [--seed 42]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import secrets
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rebang.bloggers.subscriptions import _usable_translation  # noqa: E402
from rebang.chinese_news import chinese_text, public_text  # noqa: E402
from rebang.translate.reply import ReplyState, parse_reply  # noqa: E402
from tools.translate_deepseek import SYSTEM as NEW_SYSTEM  # noqa: E402

OFFICIAL_API_URL = 'https://api.deepseek.com/chat/completions'
OFFICIAL_HOST = 'api.deepseek.com'
OFFICIAL_PATH = '/chat/completions'
MODEL = 'deepseek-flash'
MAX_AUTO_RETRIES = 0
MAX_REQUESTS = 2
MAX_TOKENS_PER_REQUEST = 4096
MAX_TOTAL_TOKENS = 30_000
MAX_TOTAL_COST_CNY = 2.0
REQUEST_TIMEOUT_SECONDS = 90
MAX_RESPONSE_BYTES = 1_048_576

# Conservative upper-bound rates (CNY per 1M tokens) so cost is never underestimated.
ESTIMATED_INPUT_CNY_PER_1M = 4.0
ESTIMATED_OUTPUT_CNY_PER_1M = 16.0

REQUIRED_GENRES = ('title', 'summary', 'long_body', 'body_block', 'comment')
EXPECTED_SAMPLE_COUNT = 10

FORBIDDEN_OUTPUT_NAMES = frozenset({
    'tg.db',
    'cache.json',
    'pending.json',
    'translations.json',
    'requests.sqlite3',
    'deepseek-usage.jsonl',
    'refs.json',
    '.env',
    'halt',
})
FORBIDDEN_OUTPUT_SUFFIXES = ('.db', '.sqlite', '.sqlite3', '.pem', '.key')

_BEARER_RE = re.compile(r'Bearer\s+\S+', re.IGNORECASE)
_SK_KEY_RE = re.compile(r'sk-[A-Za-z0-9_-]{6,}')

# Verbatim baseline SYSTEM prompt from origin/main (before item:692 Wave 2 PR-1).
OLD_SYSTEM = (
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


@dataclass(frozen=True)
class Sample:
    id: str
    genre: str
    text: str


# 100% synthetic English corpus covering 5 genres (2 samples each).
# Never loaded from disk, database, cache, or production feeds.
SYNTHETIC_SAMPLES: tuple[Sample, ...] = (
    Sample(
        id='1',
        genre='title',
        text='OpenAI Unveils GPT-5 API as Chipmakers Race to Move the Needle on 40% Lower Latency',
    ),
    Sample(
        id='2',
        genre='title',
        text="Why Throwing Cold Water on Vibe Coding Misses the Real Shift Behind GitHub's 2026 Developer Surge",
    ),
    Sample(
        id='3',
        genre='summary',
        text=(
            'Having spent 18 months negotiating what insiders once called the mother of all deals, '
            'two European cloud providers walked away from the $4.2 billion merger after regulators warned '
            'that bundling NVIDIA H200 capacity with proprietary lock-in contracts would stifle smaller rivals.'
        ),
    ),
    Sample(
        id='4',
        genre='summary',
        text=(
            'While enterprise leaders hoping for a silver bullet have rushed to deploy Claude Code across '
            'legacy repositories, a new benchmark of 1,200 engineering teams shows productivity gains only '
            'materialize once code review bottlenecks are fixed.'
        ),
    ),
    Sample(
        id='5',
        genre='long_body',
        text=(
            'For nearly a decade, municipal utilities treated grid storage as an afterthought, content to '
            'kick the can down the road whenever peak summer demand strained aging substations. That calculus '
            'flipped in 2025, when data center operators in three Midwest states signed 15-year power '
            'agreements totaling 6.8 gigawatts.\n\n'
            '"We are no longer planning for steady 2% annual load growth," said Elena Morales, chief engineer '
            'at Plains Power, noting that battery deployments will need to triple before 2029 just to keep '
            'regional reserve margins above 14%.'
        ),
    ),
    Sample(
        id='6',
        genre='long_body',
        text=(
            'Seldom have open-weight models closed the performance gap with frontier APIs so quickly without '
            'burning through nine-figure training budgets. By pairing tighter data curation with sparse '
            'routing, small labs using Python and DeepSeek tooling are shipping domain assistants in weeks '
            'rather than quarters.\n\n'
            'Still, latency tells only half the story:\n'
            '- Memory bandwidth remains the real bottleneck on 80GB accelerators.\n'
            '- Tool-calling reliability still drops sharply after 12 consecutive Agent steps.'
        ),
    ),
    Sample(
        id='7',
        genre='body_block',
        text=(
            'Not until quarterly filings landed on Tuesday did analysts confront the elephant in the room: '
            'despite record 31% revenue growth from AI inference workloads, capital expenditure at the three '
            'largest hyperscalers jumped to $64 billion, leaving free cash flow thinner than at any point '
            'since 2019.'
        ),
    ),
    Sample(
        id='8',
        genre='body_block',
        text=(
            'Built specifically for small teams that need to hit the ground running without hiring a '
            'dedicated DevOps crew, the v2.4 release cuts cold-start times from 950 milliseconds to '
            '180 milliseconds while keeping full SQLite compatibility.'
        ),
    ),
    Sample(
        id='9',
        genre='comment',
        text=(
            "Honestly, I'm tired of folks acting like every new Agent framework is magic. We burned the "
            'midnight oil for three weeks migrating our pipeline, only to realize a 60-line Python script '
            'beat it on both speed and sanity.'
        ),
    ),
    Sample(
        id='10',
        genre='comment',
        text=(
            'Take those viral 10x benchmark threads with a giant grain of salt—"it works on my demo repo" '
            'is not the same thing as surviving Monday morning traffic with 50,000 real users.'
        ),
    ),
)


class SecurityViolationError(ValueError):
    """Raised when a hardcoded security invariant is violated."""


class RedirectForbiddenError(RuntimeError):
    """Raised immediately when an HTTP redirect (301/302/303/307/308) is attempted."""


class BudgetExceededError(RuntimeError):
    """Raised when token or CNY cost caps would be or have been exceeded."""


class LiveEvalError(RuntimeError):
    """Raised on any non-redirect live API failure; never retries automatically."""


class ForbiddenRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Explicitly reject every HTTP redirect so Authorization headers never leave api.deepseek.com."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RedirectForbiddenError(f'HTTP redirect {code} is strictly forbidden')

    def http_error_301(self, req, fp, code, msg, headers):
        raise RedirectForbiddenError('HTTP redirect 301 is strictly forbidden')

    def http_error_302(self, req, fp, code, msg, headers):
        raise RedirectForbiddenError('HTTP redirect 302 is strictly forbidden')

    def http_error_303(self, req, fp, code, msg, headers):
        raise RedirectForbiddenError('HTTP redirect 303 is strictly forbidden')

    def http_error_307(self, req, fp, code, msg, headers):
        raise RedirectForbiddenError('HTTP redirect 307 is strictly forbidden')

    def http_error_308(self, req, fp, code, msg, headers):
        raise RedirectForbiddenError('HTTP redirect 308 is strictly forbidden')


def build_safe_opener() -> urllib.request.OpenerDirector:
    """Build a minimal HTTPS-only opener: no env proxies, no file/http/ftp handlers, no redirects."""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler())
    opener.add_handler(ForbiddenRedirectHandler())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.UnknownHandler())
    return opener


def redact_secret(text: str, secret: str | None = None) -> str:
    """Strip any API key or Authorization Bearer token from error text or logs."""
    cleaned = str(text)
    if secret:
        cleaned = cleaned.replace(secret, '[REDACTED]')
    cleaned = _BEARER_RE.sub('Bearer [REDACTED]', cleaned)
    cleaned = _SK_KEY_RE.sub('[REDACTED_KEY]', cleaned)
    return cleaned


def validate_official_api_url(url: str) -> str:
    """Enforce exact official DeepSeek HTTPS endpoint; reject any non-official URL."""
    if not isinstance(url, str) or not url or url != url.strip():
        raise SecurityViolationError('API URL must be a clean non-empty string')
    parts = urlsplit(url)
    if parts.scheme != 'https':
        raise SecurityViolationError('API URL scheme must be https')
    if parts.username is not None or parts.password is not None:
        raise SecurityViolationError('API URL must not contain userinfo')
    if parts.hostname != OFFICIAL_HOST:
        raise SecurityViolationError(f'API URL host must be strictly {OFFICIAL_HOST}')
    if parts.netloc not in (OFFICIAL_HOST, f'{OFFICIAL_HOST}:443'):
        raise SecurityViolationError(f'API URL netloc must be strictly {OFFICIAL_HOST}')
    try:
        port = parts.port
    except ValueError:
        raise SecurityViolationError('API URL has invalid port') from None
    if port not in (None, 443):
        raise SecurityViolationError('API URL port must be empty or 443')
    if parts.path != OFFICIAL_PATH or parts.query or parts.fragment:
        raise SecurityViolationError(f'API URL must be exactly {OFFICIAL_API_URL}')
    if url != OFFICIAL_API_URL:
        raise SecurityViolationError(f'API URL must be exactly {OFFICIAL_API_URL}')
    return url


def validate_model(model: str) -> str:
    if not isinstance(model, str) or model != MODEL:
        raise SecurityViolationError(f'model must be strictly {MODEL}')
    return model


def validate_budget_caps(max_total_tokens: int, max_total_cost_cny: float) -> tuple[int, float]:
    if isinstance(max_total_tokens, bool) or not isinstance(max_total_tokens, int):
        raise SecurityViolationError('max_total_tokens must be an integer')
    if max_total_tokens <= 0 or max_total_tokens > MAX_TOTAL_TOKENS:
        raise SecurityViolationError(f'max_total_tokens must be in (0, {MAX_TOTAL_TOKENS}]')
    if isinstance(max_total_cost_cny, bool) or not isinstance(max_total_cost_cny, (int, float)):
        raise SecurityViolationError('max_total_cost_cny must be numeric')
    cost = float(max_total_cost_cny)
    if not math.isfinite(cost) or cost <= 0.0 or cost > MAX_TOTAL_COST_CNY:
        raise SecurityViolationError(f'max_total_cost_cny must be in (0, {MAX_TOTAL_COST_CNY}]')
    return max_total_tokens, cost


def _has_adjacent_parts(parts: tuple[str, ...], first: str, second: str) -> bool:
    lowered = [p.lower() for p in parts]
    return any(lowered[i] == first and lowered[i + 1] == second for i in range(len(lowered) - 1))


def _has_forbidden_var_dir(parts: tuple[str, ...]) -> bool:
    lowered = [p.lower() for p in parts]
    start = 0
    if lowered[:3] == ['/', 'private', 'var'] and len(lowered) > 3 and lowered[3] in ('folders', 'tmp'):
        start = 4
    elif lowered[:2] == ['/', 'var'] and len(lowered) > 2 and lowered[2] in ('folders', 'tmp'):
        start = 3
    return 'var' in lowered[start:-1]


def validate_output_path(out_path: str | Path, *, repo_root: Path = REPO_ROOT) -> Path:
    """Reject writing to the repository tree, .git, var/, or any DB/cache/secret path."""
    if not isinstance(out_path, (str, Path)):
        raise SecurityViolationError('output path must be a string or Path')
    raw_str = str(out_path).strip()
    if not raw_str or '\x00' in raw_str:
        raise SecurityViolationError('output path must be non-empty and free of NUL bytes')
    raw = Path(raw_str).expanduser()
    if raw.is_symlink():
        raise SecurityViolationError('output path must not be a symlink')
    resolved = raw.resolve(strict=False)
    repo_resolved = Path(repo_root).resolve(strict=False)

    if resolved == repo_resolved or repo_resolved in resolved.parents:
        raise SecurityViolationError('output path must be outside the repository working tree')
    for candidate in (raw, resolved):
        parts_lower = tuple(p.lower() for p in candidate.parts)
        if '.git' in parts_lower:
            raise SecurityViolationError('output path must not target .git')
        if _has_adjacent_parts(candidate.parts, 'var', 'rebang') or _has_forbidden_var_dir(candidate.parts):
            raise SecurityViolationError('output path must not target var/ state')
        name_lower = candidate.name.lower()
        if name_lower in FORBIDDEN_OUTPUT_NAMES or name_lower.startswith('.env.'):
            raise SecurityViolationError(f'output path must not target forbidden filename {candidate.name}')
        if candidate.suffix.lower() in FORBIDDEN_OUTPUT_SUFFIXES:
            raise SecurityViolationError(f'output path must not use forbidden suffix {candidate.suffix}')
    if resolved.exists() and resolved.is_dir():
        raise SecurityViolationError('output path must be a file path, not a directory')
    return resolved


def derive_blind_sheet_path(out_path: Path) -> Path:
    stem = out_path.stem
    if stem.endswith('.blind'):
        stem = stem[:-6] or 'eval'
    return out_path.with_name(f'{stem}.blind.md')


def validate_samples(samples: tuple[Sample, ...] = SYNTHETIC_SAMPLES) -> dict[str, int]:
    if len(samples) != EXPECTED_SAMPLE_COUNT:
        raise SecurityViolationError(f'expected {EXPECTED_SAMPLE_COUNT} synthetic samples, got {len(samples)}')
    ids = [s.id for s in samples]
    if ids != [str(i) for i in range(1, EXPECTED_SAMPLE_COUNT + 1)]:
        raise SecurityViolationError('synthetic sample IDs must be strictly "1".."10"')
    counts = {genre: 0 for genre in REQUIRED_GENRES}
    for s in samples:
        if s.genre not in counts:
            raise SecurityViolationError(f'unexpected sample genre {s.genre!r}')
        if not isinstance(s.text, str) or not s.text.strip():
            raise SecurityViolationError(f'sample {s.id} text must be non-empty')
        counts[s.genre] += 1
    if any(v != 2 for v in counts.values()):
        raise SecurityViolationError(f'each required genre must have exactly 2 samples, got {counts}')
    return counts


def estimate_tokens(text: str) -> int:
    """Conservative token count estimator (~3 UTF-8 bytes per token)."""
    if not text:
        return 0
    return max(1, (len(text.encode('utf-8')) + 2) // 3)


def estimate_cost_cny(prompt_tokens: int, completion_tokens: int) -> float:
    return (
        prompt_tokens * ESTIMATED_INPUT_CNY_PER_1M
        + completion_tokens * ESTIMATED_OUTPUT_CNY_PER_1M
    ) / 1_000_000.0


def _nonneg_int(value: Any, fallback: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return fallback
    return value


class BudgetTracker:
    """Hard token and CNY cost cap enforcer (pre-check and post-check)."""

    def __init__(
        self,
        *,
        max_requests: int = MAX_REQUESTS,
        max_total_tokens: int = MAX_TOTAL_TOKENS,
        max_total_cost_cny: float = MAX_TOTAL_COST_CNY,
    ) -> None:
        max_tokens, max_cost = validate_budget_caps(max_total_tokens, max_total_cost_cny)
        if isinstance(max_requests, bool) or not isinstance(max_requests, int) or not (1 <= max_requests <= MAX_REQUESTS):
            raise SecurityViolationError(f'max_requests must be in [1, {MAX_REQUESTS}]')
        self.max_requests = max_requests
        self.max_total_tokens = max_tokens
        self.max_total_cost_cny = max_cost
        self.requests_sent = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.estimated_cost_cny = 0.0

    def reserve_before_request(self, est_prompt_tokens: int, request_max_tokens: int) -> None:
        if self.requests_sent + 1 > self.max_requests:
            raise BudgetExceededError(f'request limit exceeded ({self.requests_sent + 1} > {self.max_requests})')
        if request_max_tokens <= 0 or request_max_tokens > MAX_TOKENS_PER_REQUEST:
            raise BudgetExceededError(
                f'request max_tokens {request_max_tokens} exceeds hard cap {MAX_TOKENS_PER_REQUEST}'
            )
        projected_tokens = self.total_tokens + est_prompt_tokens + request_max_tokens
        if projected_tokens > self.max_total_tokens:
            raise BudgetExceededError(
                f'projected total tokens {projected_tokens} exceeds hard cap {self.max_total_tokens}'
            )
        projected_cost = self.estimated_cost_cny + estimate_cost_cny(est_prompt_tokens, request_max_tokens)
        if projected_cost > self.max_total_cost_cny:
            raise BudgetExceededError(
                f'projected cost ¥{projected_cost:.4f} exceeds hard cap ¥{self.max_total_cost_cny:.2f}'
            )

    def record_after_request(
        self,
        usage: Any,
        *,
        fallback_prompt_tokens: int,
        fallback_completion_tokens: int,
    ) -> dict[str, Any]:
        u = usage if isinstance(usage, dict) else {}
        p_tok = _nonneg_int(u.get('prompt_tokens'), fallback_prompt_tokens)
        c_tok = _nonneg_int(u.get('completion_tokens'), fallback_completion_tokens)
        reported_total = _nonneg_int(u.get('total_tokens'), p_tok + c_tok)
        req_total = max(p_tok + c_tok, reported_total)
        extra_tokens = max(0, req_total - (p_tok + c_tok))
        req_cost = estimate_cost_cny(p_tok, c_tok + extra_tokens)

        self.requests_sent += 1
        self.prompt_tokens += p_tok
        self.completion_tokens += c_tok + extra_tokens
        self.total_tokens += req_total
        self.estimated_cost_cny += req_cost

        if self.total_tokens > self.max_total_tokens:
            raise BudgetExceededError(
                f'actual total tokens {self.total_tokens} exceeded hard cap {self.max_total_tokens}'
            )
        if self.estimated_cost_cny > self.max_total_cost_cny:
            raise BudgetExceededError(
                f'actual estimated cost ¥{self.estimated_cost_cny:.4f} exceeded hard cap ¥{self.max_total_cost_cny:.2f}'
            )
        return {
            'prompt_tokens': p_tok,
            'completion_tokens': c_tok,
            'total_tokens': req_total,
            'estimated_cost_cny': round(req_cost, 6),
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            'requests_sent': self.requests_sent,
            'max_requests': self.max_requests,
            'prompt_tokens': self.prompt_tokens,
            'completion_tokens': self.completion_tokens,
            'total_tokens': self.total_tokens,
            'max_total_tokens': self.max_total_tokens,
            'estimated_cost_cny': round(self.estimated_cost_cny, 6),
            'max_total_cost_cny': self.max_total_cost_cny,
        }


def build_request_body(
    system_prompt: str,
    samples: tuple[Sample, ...] = SYNTHETIC_SAMPLES,
    *,
    model: str = MODEL,
) -> dict[str, Any]:
    validate_model(model)
    payload = {s.id: s.text for s in samples}
    user_json = json.dumps(payload, ensure_ascii=False)
    n_chars = sum(len(s.text) for s in samples)
    max_tokens = min(MAX_TOKENS_PER_REQUEST, max(2048, n_chars * 2 + 1024))
    return {
        'model': model,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_json},
        ],
        'response_format': {'type': 'json_object'},
        'max_tokens': max_tokens,
        'stream': False,
        'thinking': {'type': 'disabled'},
        'temperature': 0.2,
    }


def evaluate_gates(
    samples: tuple[Sample, ...],
    translations: dict[str, str | None],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    per_sample: dict[str, dict[str, Any]] = {}
    present_count = 0
    ch_passed = 0
    pub_passed = 0
    usable_passed = 0
    all_passed = 0
    newline_preserved = 0

    for s in samples:
        zh = translations.get(s.id)
        present = isinstance(zh, str) and bool(zh.strip())
        ch_ok = bool(present and chinese_text(zh))
        pub_ok = bool(present and public_text(zh))
        usable_ok = bool(present and _usable_translation(s.text, zh))
        nl_ok = bool(present and zh.count('\n') == s.text.count('\n'))
        all_ok = ch_ok and pub_ok and usable_ok

        present_count += int(present)
        ch_passed += int(ch_ok)
        pub_passed += int(pub_ok)
        usable_passed += int(usable_ok)
        all_passed += int(all_ok)
        newline_preserved += int(nl_ok)

        per_sample[s.id] = {
            'genre': s.genre,
            'present': present,
            'chinese_text': ch_ok,
            'public_text': pub_ok,
            'usable_translation': usable_ok,
            'all_gates_passed': all_ok,
            'newline_preserved': nl_ok,
        }

    total = len(samples)
    summary = {
        'total_samples': total,
        'json_complete_count': present_count,
        'json_complete_rate': round(present_count / total, 4) if total else 0.0,
        'chinese_text_passed': ch_passed,
        'public_text_passed': pub_passed,
        'usable_translation_passed': usable_passed,
        'all_gates_passed': all_passed,
        'newline_preserved_count': newline_preserved,
    }
    return per_sample, summary


def call_deepseek_once(
    label: str,
    system_prompt: str,
    samples: tuple[Sample, ...],
    *,
    api_key: str,
    budget: BudgetTracker,
    opener: Any = None,
    api_url: str = OFFICIAL_API_URL,
    model: str = MODEL,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Execute exactly ONE request with zero automatic retries and strict security locks."""
    validated_url = validate_official_api_url(api_url)
    validated_model = validate_model(model)
    if not isinstance(api_key, str) or not api_key.strip():
        raise SecurityViolationError('DEEPSEEK_API_KEY must be set for --run-live')

    body = build_request_body(system_prompt, samples, model=validated_model)
    est_prompt_tokens = estimate_tokens(body['messages'][0]['content']) + estimate_tokens(body['messages'][1]['content'])
    budget.reserve_before_request(est_prompt_tokens, body['max_tokens'])

    req = urllib.request.Request(
        validated_url,
        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + api_key,
        },
    )
    active_opener = opener if opener is not None else build_safe_opener()
    try:
        with active_opener.open(req, timeout=timeout) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    except RedirectForbiddenError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            raise RedirectForbiddenError(f'HTTP redirect {exc.code} is strictly forbidden') from None
        raise LiveEvalError(f'{label}: HTTP {exc.code} (0 automatic retries)') from None
    except Exception as exc:  # noqa: BLE001
        raise LiveEvalError(redact_secret(f'{label}: transport {type(exc).__name__} (0 automatic retries)', api_key)) from None

    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        raise LiveEvalError(f'{label}: response exceeded {MAX_RESPONSE_BYTES} bytes cap (0 automatic retries)')

    try:
        reply = json.loads(raw_bytes.decode('utf-8'))
    except Exception as exc:  # noqa: BLE001
        raise LiveEvalError(f'{label}: invalid JSON response ({type(exc).__name__}, 0 automatic retries)') from None

    if not isinstance(reply, dict):
        raise LiveEvalError(f'{label}: API response must be a JSON object')

    raw_content = ''
    finish_reason = None
    try:
        choice = reply['choices'][0]
        finish_reason = choice.get('finish_reason')
        raw_content = choice['message'].get('content')
    except Exception as exc:  # noqa: BLE001
        raise LiveEvalError(f'{label}: malformed choices payload ({type(exc).__name__})') from None

    fallback_completion = estimate_tokens(raw_content) if isinstance(raw_content, str) else 0
    req_usage = budget.record_after_request(
        reply.get('usage'),
        fallback_prompt_tokens=est_prompt_tokens,
        fallback_completion_tokens=fallback_completion,
    )

    parsed = parse_reply(raw_content)
    if parsed.state is not ReplyState.COMPLETE:
        raise LiveEvalError(f'{label}: incomplete or invalid translation JSON ({parsed.state.name})')

    translations: dict[str, str | None] = {}
    missing_keys: list[str] = []
    for s in samples:
        val = parsed.slots.get(s.id)
        if isinstance(val, str) and val.strip():
            translations[s.id] = val.strip()
        else:
            translations[s.id] = None
            missing_keys.append(s.id)

    per_sample_gates, gate_summary = evaluate_gates(samples, translations)
    return {
        'label': label,
        'model': validated_model,
        'finish_reason': finish_reason,
        'reply_state': parsed.state.name,
        'usage': req_usage,
        'missing_keys': missing_keys,
        'translations': translations,
        'gates': per_sample_gates,
        'metrics': gate_summary,
    }


def build_blind_review(
    samples: tuple[Sample, ...],
    old_translations: dict[str, str | None],
    new_translations: dict[str, str | None],
    *,
    seed: int | None = None,
) -> tuple[int, list[dict[str, Any]], dict[str, dict[str, str]], str]:
    actual_seed = secrets.randbits(64) if seed is None else int(seed)
    rng = random.Random(actual_seed)
    blind_items: list[dict[str, Any]] = []
    blind_key: dict[str, dict[str, str]] = {}

    md_lines = [
        '# 译文自然度 A/B 匿名盲评单（item:692 波次 2 · PR-1）',
        '',
        '- 本盲评单已逐条随机洗牌，选项 A / B 不对应固定版本。',
        '- 请逐条从以下 4 项盲评并给出胜出项（A / B / 平）：',
        '  1. 自然度（是否消除倒装与译制腔、俗语是否自然意译）；',
        '  2. 忠实度（数字、专名、引语是否零错漏）；',
        '  3. 体裁贴切度（新闻/文章书面自然，评论/引语保留原语气）；',
        '  4. 排版保持（原有换行与列表符号是否完整保留）。',
        '',
    ]

    for s in samples:
        new_is_a = bool(rng.getrandbits(1))
        opt_a = (new_translations.get(s.id) if new_is_a else old_translations.get(s.id)) or ''
        opt_b = (old_translations.get(s.id) if new_is_a else new_translations.get(s.id)) or ''
        blind_items.append({
            'id': s.id,
            'genre': s.genre,
            'source': s.text,
            'A': opt_a,
            'B': opt_b,
        })
        blind_key[s.id] = {
            'A': 'new' if new_is_a else 'old',
            'B': 'old' if new_is_a else 'new',
        }
        md_lines.extend([
            f'## 样本 {s.id}（体裁：{s.genre}）',
            '',
            '### 英文原文',
            s.text,
            '',
            '### 译文 A',
            opt_a,
            '',
            '### 译文 B',
            opt_b,
            '',
            '- 盲评结论：`A 胜 / B 胜 / 平`（附简短理由）',
            '',
        ])

    return actual_seed, blind_items, blind_key, '\n'.join(md_lines)


def run_dry_run(
    *,
    api_url: str = OFFICIAL_API_URL,
    model: str = MODEL,
    samples: tuple[Sample, ...] = SYNTHETIC_SAMPLES,
) -> dict[str, Any]:
    """Offline verification of samples, payloads, security locks, and worst-case budget."""
    genre_counts = validate_samples(samples)
    validated_url = validate_official_api_url(api_url)
    validated_model = validate_model(model)
    if not OLD_SYSTEM.strip() or not NEW_SYSTEM.strip() or NEW_SYSTEM == OLD_SYSTEM:
        raise SecurityViolationError('NEW_SYSTEM must differ from OLD_SYSTEM and both must be non-empty')

    opener = build_safe_opener()
    has_redirect_guard = any(isinstance(h, ForbiddenRedirectHandler) for h in opener.handlers)
    has_proxy_handler = any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers)
    has_https_handler = any(isinstance(h, urllib.request.HTTPSHandler) for h in opener.handlers)
    has_http_or_file = any(
        isinstance(h, (urllib.request.HTTPHandler, urllib.request.FileHandler, urllib.request.FTPHandler))
        for h in opener.handlers
    )
    if not has_redirect_guard or has_proxy_handler or not has_https_handler or has_http_or_file:
        raise SecurityViolationError('safe opener invariants failed')

    old_body = build_request_body(OLD_SYSTEM, samples, model=validated_model)
    new_body = build_request_body(NEW_SYSTEM, samples, model=validated_model)

    budget = BudgetTracker()
    per_variant = {}
    est_prompt_total = 0
    est_max_completion_total = 0
    for variant, body in (('old', old_body), ('new', new_body)):
        est_prompt = estimate_tokens(body['messages'][0]['content']) + estimate_tokens(body['messages'][1]['content'])
        budget.reserve_before_request(est_prompt, body['max_tokens'])
        # Simulate worst-case completion equal to max_tokens to verify hard cap headroom.
        budget.requests_sent += 1
        budget.prompt_tokens += est_prompt
        budget.completion_tokens += body['max_tokens']
        budget.total_tokens += est_prompt + body['max_tokens']
        budget.estimated_cost_cny += estimate_cost_cny(est_prompt, body['max_tokens'])
        est_prompt_total += est_prompt
        est_max_completion_total += body['max_tokens']
        per_variant[variant] = {
            'system_chars': len(body['messages'][0]['content']),
            'user_chars': len(body['messages'][1]['content']),
            'est_prompt_tokens': est_prompt,
            'max_tokens': body['max_tokens'],
        }

    return {
        'mode': 'dry-run',
        'network_calls': 0,
        'api_url': validated_url,
        'model': validated_model,
        'max_auto_retries': MAX_AUTO_RETRIES,
        'redirect_forbidden': True,
        'env_proxy_disabled': True,
        'sample_count': len(samples),
        'genre_counts': genre_counts,
        'prompts_differ': NEW_SYSTEM != OLD_SYSTEM,
        'payloads': per_variant,
        'budget_worst_case': {
            'planned_requests': MAX_REQUESTS,
            'est_prompt_tokens': est_prompt_total,
            'max_completion_tokens': est_max_completion_total,
            'worst_case_total_tokens': est_prompt_total + est_max_completion_total,
            'hard_max_total_tokens': MAX_TOTAL_TOKENS,
            'worst_case_cost_cny': round(estimate_cost_cny(est_prompt_total, est_max_completion_total), 6),
            'hard_max_cost_cny': MAX_TOTAL_COST_CNY,
        },
    }


def run_live_eval(
    out_path: str | Path,
    *,
    seed: int | None = None,
    api_key: str | None = None,
    opener: Any = None,
    api_url: str = OFFICIAL_API_URL,
    model: str = MODEL,
    max_total_tokens: int = MAX_TOTAL_TOKENS,
    max_total_cost_cny: float = MAX_TOTAL_COST_CNY,
    samples: tuple[Sample, ...] = SYNTHETIC_SAMPLES,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Run live A/B evaluation (strictly 2 requests, 0 retries) and write explicit output files."""
    validate_samples(samples)
    validated_url = validate_official_api_url(api_url)
    validated_model = validate_model(model)
    max_tokens_cap, max_cost_cap = validate_budget_caps(max_total_tokens, max_total_cost_cny)

    report_path = validate_output_path(out_path, repo_root=repo_root)
    blind_path = validate_output_path(derive_blind_sheet_path(report_path), repo_root=repo_root)
    if blind_path == report_path:
        raise SecurityViolationError('blind sheet path must be distinct from report path')

    secret = api_key if api_key is not None else os.environ.get('DEEPSEEK_API_KEY', '')
    if not isinstance(secret, str) or not secret.strip():
        raise SecurityViolationError('DEEPSEEK_API_KEY environment variable is required for --run-live')

    budget = BudgetTracker(
        max_requests=MAX_REQUESTS,
        max_total_tokens=max_tokens_cap,
        max_total_cost_cny=max_cost_cap,
    )

    old_result = call_deepseek_once(
        'old',
        OLD_SYSTEM,
        samples,
        api_key=secret,
        budget=budget,
        opener=opener,
        api_url=validated_url,
        model=validated_model,
    )
    new_result = call_deepseek_once(
        'new',
        NEW_SYSTEM,
        samples,
        api_key=secret,
        budget=budget,
        opener=opener,
        api_url=validated_url,
        model=validated_model,
    )

    actual_seed, blind_items, blind_key, blind_markdown = build_blind_review(
        samples,
        old_result['translations'],
        new_result['translations'],
        seed=seed,
    )

    report = {
        'meta': {
            'api_url': validated_url,
            'model': validated_model,
            'max_auto_retries': MAX_AUTO_RETRIES,
            'sample_count': len(samples),
            'seed': actual_seed,
            'blind_sheet_path': str(blind_path),
        },
        'budget': budget.snapshot(),
        'runs': {
            'old': old_result,
            'new': new_result,
        },
        'blind_key': blind_key,
        'blind_items': blind_items,
    }

    report_json = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if secret in report_json or secret in blind_markdown:
        raise SecurityViolationError('refusing to write output containing API secret')

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_json, encoding='utf-8')
    blind_path.write_text(blind_markdown, encoding='utf-8')

    return {
        'mode': 'run-live',
        'report_path': str(report_path),
        'blind_sheet_path': str(blind_path),
        'seed': actual_seed,
        'budget': budget.snapshot(),
        'old_metrics': old_result['metrics'],
        'new_metrics': new_result['metrics'],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Synthetic A/B prompt evaluation for tools/translate_deepseek.py (hard-locked to official DeepSeek Flash).'
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run', action='store_true', help='Offline validation of samples, security locks, and budget.')
    mode.add_argument('--run-live', action='store_true', help='Run 2 live requests (old vs new) and write report + blind sheet.')
    parser.add_argument('--out', default=None, help='Explicit JSON report output path (required for --run-live; must be outside repo).')
    parser.add_argument('--seed', type=int, default=None, help='Optional RNG seed for reproducible A/B blind shuffling.')
    args = parser.parse_args(argv)

    secret_hint = os.environ.get('DEEPSEEK_API_KEY') if args.run_live else None
    try:
        if args.dry_run:
            if args.out is not None:
                raise SecurityViolationError('--out cannot be combined with --dry-run')
            summary = run_dry_run()
        else:
            if not args.out:
                raise SecurityViolationError('--out <path> is required when using --run-live')
            summary = run_live_eval(args.out, seed=args.seed)
    except (SecurityViolationError, BudgetExceededError, RedirectForbiddenError) as exc:
        msg = redact_secret(str(exc), secret_hint)
        print(json.dumps({'error': msg, 'type': type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
        return 2
    except LiveEvalError as exc:
        msg = redact_secret(str(exc), secret_hint)
        print(json.dumps({'error': msg, 'type': type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
