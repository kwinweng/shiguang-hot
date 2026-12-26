"""Wave-2B longform points sidecar generator and static-site builder re-verification export.

Key invariants (A1-A16, B1-B7):
- Default-off gate: periodic mode executes ONLY when `<archive_dir>/ENABLED` regular file exists;
  otherwise immediately exits 0 with zero network requests and zero file writes.
- Zero paid fallback: `ALLOW_DEEPSEEK_FALLBACK = False`, `MAX_RETRIES = 0`, locked to `flash-lite`,
  explicit `max_tokens = 500`. Gateway config is read inside Python via `rebang/private_file.py`
  (never passed via shell variables).
- Real wall-clock hard timeout (`<= 30s`): runs each HTTP call in an isolated child process and
  kills its process group with SIGKILL if wall-clock exceeds timeout (catches slow-trickle responses).
- Reserve-first atomic ledger: reserves 1 run + estimated tokens before requesting; keeps estimate
  on failure/timeout/kill and never retries the same item today.
- Sidecar archive only: writes atomic records to `var/rebang/longform-points/` (7-day retention),
  NEVER writes `site-v11/data/`.
- Builder re-verification (`write_longform_points_site_data`): reads archive, re-verifies every
  entry against current public body (`content_hash` + full deterministic verifier), re-serializes
  clean `site-v11/data/longform-points.json` with safe keys only, degrades safely on any corrupt file.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import uuid
from typing import Any

from rebang.ai_gateway import (
    DEFAULT_TRANSLATE_MODEL,
    ENV_GATEWAY_TOKEN,
    ENV_GATEWAY_URL,
    GatewayConfig,
    GatewayConfigError,
    resolve_gateway_config,
    sanitize_usage,
)
from rebang.longform_points.ledger import (
    LEDGER_FILENAME,
    MAX_COMPLETION_TOKENS,
    MAX_DAILY_TOKENS,
    MAX_PER_DAY,
    MAX_PER_RUN,
    MAX_PER_SOURCE_PER_DAY,
    PREFLIGHT_LOOKBACK_HOURS,
    RUNS_LOG_FILENAME,
    STATUS_FILENAME,
    LedgerCorruptedError,
    append_run_log,
    check_preflight_logs,
    compute_zero_output_health,
    estimate_request_tokens,
    finalize_budget,
    load_ledger,
    normalize_beijing,
    reserve_budget,
    summarize_daily_ledger,
    write_json_atomic,
)
from rebang.longform_points.select import (
    is_schedule_hour,
    load_priority_ids,
    load_public_site_items,
    select_candidates,
)
from rebang.longform_points.verify import (
    MAX_POINTS_PER_ARTICLE,
    MIN_POINTS_PER_ARTICLE,
    allowed_slot_indices,
    compute_content_hash,
    extract_slots,
    verify_points_against_item,
)
from rebang.private_file import PrivateFileError, default_home, read_private

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_DIR = ROOT / 'var' / 'rebang' / 'longform-points'
DEFAULT_SITE_DATA_DIR = ROOT / 'site-v11' / 'data'
DEFAULT_LOGS_DIR = ROOT / 'var' / 'rebang' / 'logs'
DEFAULT_LOG_PATH = DEFAULT_LOGS_DIR / 'longform-points.jsonl'
ENABLED_FILENAME = 'ENABLED'
ARCHIVE_ITEMS_DIRNAME = 'items'

ARCHIVE_RECORD_SCHEMA = 'rebang.longform-points-record/1'
SITE_DATA_SCHEMA = 'rebang.longform-points/1'
KEEP_DAYS = 7

MODEL = DEFAULT_TRANSLATE_MODEL  # 'flash-lite'
ALLOW_DEEPSEEK_FALLBACK = False
MAX_RETRIES = 0
DEFAULT_WALL_CLOCK_TIMEOUT_SECONDS = 30.0
MAX_WALL_CLOCK_TIMEOUT_SECONDS = 30.0
MAX_MANUAL_SAMPLE_LIMIT = 6

_SAFE_KEY_RE = re.compile(r'^[a-f0-9]{24}\.json$')

SYSTEM_PROMPT = (
    '你是中文长文阅读导读助手。请从用户提供的带段号中文长文中提炼最多 3 条最核心的导读要点，'
    '每条必须严格绑定一个允许的段落槽号 `slot_idx`，并附带该段原文的一句精确连续引文 `quote`（优先截取该段内 12–30 字的核心短句或分句，去空白后须在 8–64 字内，逐字照抄，不做改写或标点替换），'
    '以及一句简明中文概括 `point`（8–120 字，不得包含 URL 或 HTML；仅使用所绑定 `slot_idx` 该段内原样出现的数字、百分比、日期和长度>=2的拉丁专名，不要借用文章标题或其他段落中的数字或英文专名）。'
    '只输出严格 JSON：{"points":[{"slot_idx":<int>,"quote":"<原文精确子串>","point":"<中文概括>"}]}，不要输出多余文字。'
)


class _GatewayCallError(RuntimeError):
    def __init__(
        self,
        reason: str,
        *,
        status: str = 'error',
        http_status: int | None = None,
        error_code: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.http_status = http_status
        self.error_code = error_code
        self.usage = usage or {}


def is_enabled(archive_dir: Path) -> bool:
    """Return True iff `<archive_dir>/ENABLED` exists as a regular non-symlink file."""
    path = archive_dir / ENABLED_FILENAME
    return os.path.lexists(path) and not path.is_symlink() and path.is_file()


def default_gateway_env_path() -> Path:
    return Path(default_home()) / '.config' / 'rebang' / 'ai-gateway.env'


def load_gateway_config_from_private_file(
    *,
    gateway_env_path: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    allow_loopback: bool = False,
) -> tuple[GatewayConfig | None, str | None]:
    """Read gateway URL/token directly inside Python via rebang/private_file.py (no shell secret passing).

    Locks model to `flash-lite` (`MODEL`) and NEVER reads DeepSeek API keys.
    Returns (GatewayConfig | None, error_code | None).
    """
    parsed_env: dict[str, str] = {}
    if gateway_env_path is not None:
        env_file = Path(gateway_env_path)
        if not (os.path.lexists(env_file) or env_file.is_symlink()):
            return None, 'gateway_not_configured'
        try:
            text = read_private(env_file)
        except PrivateFileError as exc:
            return None, f'gateway_env_rejected:{exc.code}'
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            k, v = k.strip(), v.strip()
            if k in (ENV_GATEWAY_URL, ENV_GATEWAY_TOKEN) and v:
                parsed_env[k] = v
    elif env is not None:
        # Explicit test-only env injection; never reads ~/.config/rebang/ai-gateway.env.
        for k in (ENV_GATEWAY_URL, ENV_GATEWAY_TOKEN):
            val = env.get(k)
            if isinstance(val, str) and val.strip():
                parsed_env[k] = val.strip()
    else:
        env_file = default_gateway_env_path()
        if os.path.lexists(env_file) or env_file.is_symlink():
            try:
                text = read_private(env_file)
            except PrivateFileError as exc:
                return None, f'gateway_env_rejected:{exc.code}'
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                k, v = line.split('=', 1)
                k, v = k.strip(), v.strip()
                if k in (ENV_GATEWAY_URL, ENV_GATEWAY_TOKEN) and v:
                    parsed_env[k] = v

    if ENV_GATEWAY_URL not in parsed_env:
        return None, 'gateway_not_configured'

    try:
        cfg = resolve_gateway_config(
            parsed_env,
            model_env='__REBANG_LONGFORM_MODEL_LOCKED__',
            default_model=MODEL,
            allow_loopback=allow_loopback,
        )
    except GatewayConfigError as exc:
        return None, exc.code
    if cfg is None:
        return None, 'gateway_not_configured'
    return cfg, None


def build_prompt_payload(item: Mapping[str, Any]) -> dict[str, Any]:
    """Build compact slot-indexed article payload for the LLM (only allowed slots labeled)."""
    blocks = item.get('blocks')
    title = item.get('title') if isinstance(item.get('title'), str) else ''
    slots = extract_slots(blocks)
    allowed = allowed_slot_indices(blocks, title=title)
    labeled_slots = [
        {'slot_idx': idx, 'text': slots[idx]}
        for idx in sorted(allowed)
    ]
    return {
        'title': title,
        'allowed_slot_indices': sorted(allowed),
        'max_points': MAX_POINTS_PER_ARTICLE,
        'slots': labeled_slots,
    }


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def call_gateway_with_wall_timeout(
    prompt_payload: Mapping[str, Any],
    *,
    config: GatewayConfig,
    wall_timeout: float = DEFAULT_WALL_CLOCK_TIMEOUT_SECONDS,
    max_tokens: int = MAX_COMPLETION_TOKENS,
) -> tuple[str, dict[str, int]]:
    """Run a single gateway request in an isolated subprocess with hard wall-clock SIGKILL (<=30s)."""
    bounded_wall = max(0.2, min(MAX_WALL_CLOCK_TIMEOUT_SECONDS, float(wall_timeout)))
    socket_timeout = max(0.2, min(bounded_wall, 15.0))
    worker_spec = {
        'url': config.url,
        'token': config.token,
        'model': MODEL,
        'allow_loopback': config.is_loopback,
        'socket_timeout': socket_timeout,
        'wall_timeout': bounded_wall,
        'body': {
            'model': MODEL,
            'messages': [
                {'role': 'system', 'content': SYSTEM_PROMPT},
                {'role': 'user', 'content': json.dumps(prompt_payload, ensure_ascii=False)},
            ],
            'response_format': {'type': 'json_object'},
            'temperature': 0.1,
            'max_tokens': int(max_tokens),
            'stream': False,
        },
    }
    stdin_bytes = json.dumps(worker_spec, ensure_ascii=False).encode('utf-8')
    child_env = {
        'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
        'PYTHONPATH': str(ROOT),
        'PYTHONIOENCODING': 'utf-8',
    }
    if 'HOME' in os.environ:
        child_env['HOME'] = os.environ['HOME']
    if 'TMPDIR' in os.environ:
        child_env['TMPDIR'] = os.environ['TMPDIR']

    proc = subprocess.Popen(
        [sys.executable, '-m', 'rebang.longform_points._worker'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        env=child_env,
        start_new_session=True,
    )
    try:
        stdout_bytes, _ = proc.communicate(input=stdin_bytes, timeout=bounded_wall)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        raise _GatewayCallError('wall_timeout', status='timeout') from None
    except BaseException:
        _kill_process_group(proc)
        try:
            proc.wait(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        raise

    if not stdout_bytes:
        raise _GatewayCallError('worker_empty_output', status='error')
    try:
        result = json.loads(stdout_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise _GatewayCallError('worker_malformed_output', status='error') from None
    if not isinstance(result, dict):
        raise _GatewayCallError('worker_malformed_output', status='error')

    usage = sanitize_usage(result.get('usage'))
    if not result.get('ok'):
        reason = str(result.get('reason') or 'gateway_error')
        is_to = 'timeout' in reason
        raise _GatewayCallError(
            reason,
            status='timeout' if is_to else 'error',
            http_status=result.get('http_status'),
            error_code=result.get('error_code'),
            usage=usage,
        )
    content = result.get('content')
    if not isinstance(content, str) or not content.strip():
        raise _GatewayCallError('empty_content', status='error', usage=usage)
    return content, usage


def parse_model_points_json(raw_content: Any) -> list[dict[str, Any]]:
    """Extract candidate points list from model JSON output."""
    if isinstance(raw_content, dict):
        parsed = raw_content
    elif isinstance(raw_content, str):
        text = raw_content.strip()
        if text.startswith('```'):
            lines = text.splitlines()
            if len(lines) >= 3 and lines[-1].strip() == '```':
                text = '\n'.join(lines[1:-1]).strip()
        try:
            parsed = json.loads(text)
        except ValueError:
            return []
    else:
        return []
    if not isinstance(parsed, dict):
        return []
    points = parsed.get('points')
    return points if isinstance(points, list) else []


# ---------- Archive I/O & 7-day retention (A1) ----------

def _item_archive_filename(item_id: str) -> str:
    digest = hashlib.sha256(item_id.encode('utf-8')).hexdigest()[:24]
    return f'{digest}.json'


def archive_items_dir(archive_dir: Path) -> Path:
    return archive_dir / ARCHIVE_ITEMS_DIRNAME


def save_archive_record(
    archive_dir: Path,
    *,
    item_id: str,
    content_hash: str,
    points: list[dict[str, Any]],
    now: datetime,
) -> Path:
    now_bj = normalize_beijing(now)
    record = {
        'schema': ARCHIVE_RECORD_SCHEMA,
        'item_id': item_id,
        'content_hash': content_hash,
        'date': now_bj.date().isoformat(),
        'generated_at': now_bj.isoformat(timespec='seconds'),
        'ai_summary': True,
        'points': points,
    }
    target = archive_items_dir(archive_dir) / _item_archive_filename(item_id)
    write_json_atomic(target, record)
    return target


def load_archived_hashes(archive_dir: Path) -> dict[str, str]:
    """Return {item_id: content_hash} for readable valid archive records (ignores corrupt files)."""
    items_dir = archive_items_dir(archive_dir)
    if not items_dir.is_dir() or items_dir.is_symlink():
        return {}
    hashes: dict[str, str] = {}
    for entry in sorted(items_dir.iterdir()):
        if entry.is_symlink() or not entry.is_file() or not _SAFE_KEY_RE.fullmatch(entry.name):
            continue
        try:
            raw = json.loads(entry.read_bytes().decode('utf-8'))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            continue
        if (
            isinstance(raw, dict)
            and raw.get('schema') == ARCHIVE_RECORD_SCHEMA
            and isinstance(raw.get('item_id'), str)
            and isinstance(raw.get('content_hash'), str)
            and isinstance(raw.get('points'), list)
            and len(raw['points']) >= MIN_POINTS_PER_ARTICLE
        ):
            hashes[raw['item_id']] = raw['content_hash']
    return hashes


def prune_archive(archive_dir: Path, *, today: str, keep_days: int = KEEP_DAYS) -> list[str]:
    """Remove archive item files older than `keep_days` Beijing days."""
    items_dir = archive_items_dir(archive_dir)
    if not items_dir.is_dir() or items_dir.is_symlink():
        return []
    cutoff = (datetime.fromisoformat(today) - timedelta(days=max(1, keep_days - 1))).date().isoformat()
    removed: list[str] = []
    for entry in sorted(items_dir.iterdir()):
        if entry.is_symlink() or not entry.is_file() or not entry.name.endswith('.json'):
            continue
        try:
            raw = json.loads(entry.read_bytes().decode('utf-8'))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            continue
        date_str = raw.get('date') if isinstance(raw, dict) else None
        if isinstance(date_str, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', date_str) and date_str < cutoff:
            try:
                entry.unlink()
                removed.append(entry.name)
            except OSError:
                pass
    return removed


# ---------- Main Generator Orchestration ----------

def run_longform_points(
    *,
    site_data_dir: Path | str = DEFAULT_SITE_DATA_DIR,
    archive_dir: Path | str = DEFAULT_ARCHIVE_DIR,
    log_path: Path | str | None = None,
    logs_dir: Path | str | None = DEFAULT_LOGS_DIR,
    preflight_log_paths: list[Path | str] | None = None,
    gateway_env_path: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
    dry_run_sample: bool = False,
    manual_sample_dir: Path | str | None = None,
    limit: int = MAX_PER_RUN,
    wall_timeout: float = DEFAULT_WALL_CLOCK_TIMEOUT_SECONDS,
    allow_loopback: bool = False,
    caller: Callable[[dict[str, Any]], tuple[Any, Mapping[str, int]]] | None = None,
    on_after_reserve: Callable[[dict[str, Any]], None] | None = None,
    root: Path | None = ROOT,
) -> dict[str, Any]:
    """Execute one periodic or explicit manual-sample run of Wave-2B longform points.

    Always degrades safely (returns status dict, CLI exits 0) and NEVER writes to `site-v11/data/`.
    """
    started = time.monotonic()
    now_bj = normalize_beijing(now)
    today = now_bj.date().isoformat()
    site_dir = Path(site_data_dir)
    prod_archive = Path(archive_dir)

    manual_mode = manual_sample_dir is not None
    effective_archive = Path(manual_sample_dir) if manual_mode else prod_archive
    effective_log = Path(log_path) if log_path is not None else (effective_archive / RUNS_LOG_FILENAME)
    mode = 'dry_run_sample' if dry_run_sample else ('manual_sample' if manual_mode else 'scheduled')

    # Safety guard: manual_sample_dir must never target production archive or create ENABLED.
    if manual_mode:
        try:
            eff_res = effective_archive.resolve()
            prod_res = DEFAULT_ARCHIVE_DIR.resolve()
            if eff_res == prod_res or eff_res.is_relative_to(prod_res):
                return {
                    'mode': mode,
                    'status': 'skipped',
                    'reason': 'manual_dir_equals_production',
                    'date': today,
                    'hour': now_bj.hour,
                    'generated': [],
                    'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
                }
        except OSError:
            pass

    # 1. Default-off gate in periodic mode: zero requests, zero file writes, immediate exit 0.
    if mode == 'scheduled' and not is_enabled(effective_archive):
        return {
            'mode': mode,
            'status': 'skipped',
            'reason': 'disabled',
            'date': today,
            'hour': now_bj.hour,
            'generated': [],
            'points_count': 0,
            'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
        }

    def _finish(
        status: str,
        reason: str | None = None,
        *,
        item_id: str | None = None,
        points_count: int = 0,
        estimated_tokens: int = 0,
        usage: Mapping[str, int] | None = None,
        http_status: int | None = None,
        error_code: str | None = None,
        preflight_ok: bool | None = None,
        generated: list[dict[str, Any]] | None = None,
        extra: Mapping[str, Any] | None = None,
        write_log: bool = True,
    ) -> dict[str, Any]:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        has_output_now = status == 'ok' and int(points_count) > 0
        health = compute_zero_output_health(
            effective_archive,
            now=now_bj,
            log_path=effective_log if write_log else None,
            pending_date=today if (write_log and not dry_run_sample) else None,
            pending_has_output=has_output_now,
        )
        record: dict[str, Any] = {
            'at': now_bj.isoformat(timespec='seconds'),
            'date': today,
            'hour': now_bj.hour,
            'mode': mode,
            'status': status,
            'reason': reason,
            'item_id': item_id,
            'points_count': int(points_count),
            'estimated_tokens': int(estimated_tokens),
            'usage': sanitize_usage(usage) if usage else {},
            'http_status': http_status,
            'error_code': error_code,
            'elapsed_ms': elapsed_ms,
            'preflight_ok': preflight_ok,
            'zero_output_streak_days': health['zero_output_streak_days'],
            'zero_output_3d_alert': health['zero_output_3d_alert'],
            'allow_deepseek_fallback': ALLOW_DEEPSEEK_FALLBACK,
            'model': MODEL,
        }
        if write_log and not dry_run_sample:
            append_run_log(effective_archive / RUNS_LOG_FILENAME, record)
            if effective_log != (effective_archive / RUNS_LOG_FILENAME):
                append_run_log(effective_log, record)
            health = compute_zero_output_health(effective_archive, now=now_bj, log_path=effective_log)
            record['zero_output_streak_days'] = health['zero_output_streak_days']
            record['zero_output_3d_alert'] = health['zero_output_3d_alert']
            try:
                write_json_atomic(effective_archive / STATUS_FILENAME, {
                    'schema': 'rebang.longform-points-status/1',
                    'updated_at': now_bj.isoformat(timespec='seconds'),
                    **health,
                })
            except OSError:
                pass
        result = dict(record)
        result['generated'] = generated or []
        result['health'] = health
        if extra:
            result.update(extra)
        return result

    # 2. Fixed 6 daytime Beijing hours check (scheduled mode only)
    if mode == 'scheduled' and not is_schedule_hour(now_bj):
        return _finish('skipped', 'outside_schedule_hour')

    # 3. Short-window (2h) timestamped preflight check (skip in dry_run_sample)
    if not dry_run_sample:
        preflight = check_preflight_logs(
            now=now_bj,
            log_paths=preflight_log_paths,
            logs_dir=Path(logs_dir) if logs_dir is not None else None,
            archive_dir=effective_archive,
            root=root,
            env=env,
            lookback_hours=PREFLIGHT_LOOKBACK_HOURS,
        )
        if not preflight['ok']:
            return _finish(
                'skipped',
                preflight['reason'],
                preflight_ok=False,
                extra={'preflight': preflight},
            )
    else:
        preflight = {'ok': True, 'reason': None, 'checked_sources': [], 'signals': []}

    # 4. Inspect ledger early (corrupted ledger fails closed immediately, A7)
    try:
        ledger_snapshot = load_ledger(effective_archive / LEDGER_FILENAME)
    except LedgerCorruptedError as exc:
        return _finish('error', f'ledger_corrupted:{exc.code}', preflight_ok=True)

    daily = summarize_daily_ledger(ledger_snapshot, now=now_bj, max_runs=MAX_PER_DAY, max_tokens=MAX_DAILY_TOKENS)
    if mode == 'scheduled' and now_bj.hour in daily['used_hours']:
        return _finish('skipped', 'hour_slot_already_used', preflight_ok=True)
    if not dry_run_sample and daily['runs_remaining'] <= 0:
        return _finish('skipped', 'daily_run_cap_reached', preflight_ok=True)

    # 5. Load candidates from previous published site-v11/data/
    if not site_dir.is_dir():
        return _finish('skipped', 'site_data_missing', preflight_ok=True)
    public_items = load_public_site_items(site_dir)
    if not public_items:
        return _finish('skipped', 'no_public_items', preflight_ok=True)
    priority_ids = load_priority_ids(site_dir, today=today)
    archived_hashes = load_archived_hashes(effective_archive)
    candidates = select_candidates(
        public_items,
        now=now_bj,
        priority_ids=priority_ids,
        archived_hashes=archived_hashes,
        attempted_items_today=daily['attempted_items'] if not dry_run_sample else frozenset(),
        used_sources_today=daily['used_sources'] if not dry_run_sample else {},
        max_per_source=MAX_PER_SOURCE_PER_DAY,
    )
    if not candidates:
        return _finish('skipped', 'no_eligible_candidates', preflight_ok=True)

    run_limit = (
        MAX_PER_RUN
        if mode == 'scheduled'
        else max(1, min(MAX_MANUAL_SAMPLE_LIMIT, int(limit)))
    )

    if dry_run_sample:
        preview = [
            {
                'item_id': c['item_id'],
                'source_key': c['source_key'],
                'char_count': c['char_count'],
                'priority': c['priority'],
                'estimated_tokens': estimate_request_tokens(c['char_count']),
            }
            for c in candidates[:run_limit]
        ]
        return _finish(
            'dry_run',
            None,
            preflight_ok=True,
            extra={'candidates_preview': preview, 'eligible_total': len(candidates)},
            write_log=False,
        )

    # 6. Resolve gateway configuration inside Python (no shell secrets, no DeepSeek fallback)
    gw_config: GatewayConfig | None = None
    if caller is None:
        gw_config, cfg_err = load_gateway_config_from_private_file(
            gateway_env_path=gateway_env_path,
            env=env,
            allow_loopback=allow_loopback,
        )
        if cfg_err is not None or gw_config is None:
            return _finish('skipped', cfg_err or 'gateway_not_configured', preflight_ok=True)

    # 7. Process up to run_limit candidates (1 in scheduled mode)
    generated_entries: list[dict[str, Any]] = []
    last_result: dict[str, Any] | None = None

    for cand in candidates:
        if len(generated_entries) >= run_limit:
            break
        item = cand['item']
        iid = cand['item_id']
        skey = cand['source_key']
        chash = cand['content_hash']
        est_tokens = estimate_request_tokens(cand['char_count'])
        run_id = f'{today}-{now_bj.hour:02d}-{uuid.uuid4().hex[:12]}'

        # 7a. Reserve-first under exclusive fcntl lock (A7)
        try:
            reserved_ok, skip_reason, _ = reserve_budget(
                effective_archive,
                run_id=run_id,
                now=now_bj,
                item_id=iid,
                source_key=skey,
                estimated_tokens=est_tokens,
                mode=mode,
                max_runs=MAX_PER_DAY,
                max_tokens=MAX_DAILY_TOKENS,
                max_per_source=MAX_PER_SOURCE_PER_DAY,
                enforce_hour_slot=(mode == 'scheduled'),
            )
        except LedgerCorruptedError as exc:
            return _finish('error', f'ledger_corrupted:{exc.code}', preflight_ok=True)

        if not reserved_ok:
            if skip_reason in ('hour_slot_already_used', 'daily_run_cap_reached', 'daily_token_cap_reached'):
                if generated_entries:
                    break
                return _finish('skipped', skip_reason, item_id=iid, estimated_tokens=est_tokens, preflight_ok=True)
            # Item or source was concurrently reserved by another process -> try next candidate
            continue

        if on_after_reserve is not None:
            on_after_reserve({'run_id': run_id, 'item_id': iid, 'estimated_tokens': est_tokens})

        # 7b. Execute single request with hard wall-clock timeout (<=30s), 0 retries, no fallback
        prompt_payload = build_prompt_payload(item)
        try:
            if caller is not None:
                raw_reply, raw_usage = caller(prompt_payload)
                usage = sanitize_usage(raw_usage)
            else:
                assert gw_config is not None
                raw_reply, usage = call_gateway_with_wall_timeout(
                    prompt_payload,
                    config=gw_config,
                    wall_timeout=wall_timeout,
                    max_tokens=MAX_COMPLETION_TOKENS,
                )
        except _GatewayCallError as exc:
            finalize_budget(
                effective_archive,
                run_id=run_id,
                now=now_bj,
                status=exc.status,
                usage=exc.usage,
                points_count=0,
                reason=exc.reason,
            )
            last_result = _finish(
                'error',
                exc.reason,
                item_id=iid,
                estimated_tokens=est_tokens,
                usage=exc.usage,
                http_status=exc.http_status,
                error_code=exc.error_code,
                preflight_ok=True,
                generated=generated_entries,
            )
            break
        except Exception as exc:  # noqa: BLE001
            finalize_budget(
                effective_archive,
                run_id=run_id,
                now=now_bj,
                status='error',
                usage={},
                points_count=0,
                reason=f'unexpected:{type(exc).__name__}',
            )
            last_result = _finish(
                'error',
                f'unexpected:{type(exc).__name__}',
                item_id=iid,
                estimated_tokens=est_tokens,
                preflight_ok=True,
                generated=generated_entries,
            )
            break

        # 7c. Deterministic verification against article slots (A2 / B3 / B7)
        raw_points = parse_model_points_json(raw_reply)
        verified_points, reject_reasons = verify_points_against_item(raw_points, item)

        if not verified_points:
            finalize_budget(
                effective_archive,
                run_id=run_id,
                now=now_bj,
                status='rejected',
                usage=usage,
                points_count=0,
                reason=reject_reasons[0] if reject_reasons else 'verification_rejected',
            )
            last_result = _finish(
                'skipped',
                'verification_rejected',
                item_id=iid,
                points_count=0,
                estimated_tokens=est_tokens,
                usage=usage,
                preflight_ok=True,
                generated=generated_entries,
                extra={'reject_reasons': reject_reasons},
            )
            if mode == 'scheduled':
                break
            continue

        # 7d. Atomic archive write & ledger reconciliation (NEVER writes site-v11/data/)
        save_archive_record(
            effective_archive,
            item_id=iid,
            content_hash=chash,
            points=verified_points,
            now=now_bj,
        )
        prune_archive(effective_archive, today=today, keep_days=KEEP_DAYS)
        finalize_budget(
            effective_archive,
            run_id=run_id,
            now=now_bj,
            status='ok',
            usage=usage,
            points_count=len(verified_points),
        )
        generated_entries.append({
            'item_id': iid,
            'content_hash': chash,
            'points_count': len(verified_points),
        })
        last_result = _finish(
            'ok',
            None,
            item_id=iid,
            points_count=len(verified_points),
            estimated_tokens=est_tokens,
            usage=usage,
            preflight_ok=True,
            generated=generated_entries,
        )

    if last_result is not None:
        return last_result
    return _finish('skipped', 'no_candidate_reserved', preflight_ok=True)


# ---------- Static Site Builder Integration (A1 / A3 / A13 / A16) ----------

def write_longform_points_site_data(
    data_dir: Path,
    archive_dir: Path | str | None,
    public_by_id: Mapping[str, Mapping[str, Any]],
    *,
    stamp: Mapping[str, Any],
    publication: Mapping[str, Any],
    today: str,
    keep_days: int = KEEP_DAYS,
) -> dict[str, Any]:
    """Re-verify archived longform points against current public bodies and emit clean site JSON.

    Guarantees (A1, A3, A13, A16):
    - Never copies archive files verbatim; parses, verifies content_hash + full deterministic
      slot/quote/token grounding against CURRENT public item, and re-serializes clean JSON.
    - Uses safe keys only (no source/url/html/scope keys from deploy/news-sync.sh:138-153).
    - Silently drops corrupt/truncated/non-UTF-8/bad-schema/expired/revised-body entries.
    - Always writes valid `data/longform-points.json` and returns summary including `item_ids`
      for `meta.json` (`longform_point_ids`).
    """
    verified_items: dict[str, dict[str, Any]] = {}
    stats = {'loaded': 0, 'published': 0, 'dropped_corrupt': 0, 'dropped_stale': 0, 'dropped_invalid': 0}

    cutoff = (datetime.fromisoformat(today) - timedelta(days=max(1, keep_days - 1))).date().isoformat()

    if archive_dir is not None:
        arch_root = Path(archive_dir)
        items_dir = archive_items_dir(arch_root)
        if items_dir.is_dir() and not items_dir.is_symlink():
            for entry in sorted(items_dir.iterdir()):
                if entry.is_symlink() or not entry.is_file() or not entry.name.endswith('.json'):
                    continue
                stats['loaded'] += 1
                try:
                    raw = json.loads(entry.read_bytes().decode('utf-8'))
                except (OSError, UnicodeDecodeError, ValueError, RecursionError):
                    stats['dropped_corrupt'] += 1
                    continue
                if not isinstance(raw, dict) or raw.get('schema') != ARCHIVE_RECORD_SCHEMA:
                    stats['dropped_corrupt'] += 1
                    continue
                item_id = raw.get('item_id')
                arch_hash = raw.get('content_hash')
                rec_date = raw.get('date')
                generated_at = raw.get('generated_at')
                raw_points = raw.get('points')
                if (
                    not isinstance(item_id, str) or not item_id
                    or not isinstance(arch_hash, str) or not arch_hash
                    or not isinstance(rec_date, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', rec_date)
                    or not isinstance(generated_at, str) or not generated_at
                    or not isinstance(raw_points, list)
                ):
                    stats['dropped_corrupt'] += 1
                    continue
                try:
                    datetime.fromisoformat(rec_date)
                except ValueError:
                    stats['dropped_corrupt'] += 1
                    continue
                if rec_date < cutoff:
                    stats['dropped_stale'] += 1
                    continue

                current_item = public_by_id.get(item_id)
                if not isinstance(current_item, Mapping):
                    stats['dropped_stale'] += 1
                    continue

                current_hash = compute_content_hash(current_item)
                if current_hash != arch_hash:
                    stats['dropped_stale'] += 1
                    continue

                verified_points, _ = verify_points_against_item(raw_points, current_item)
                if not verified_points:
                    stats['dropped_invalid'] += 1
                    continue

                existing = verified_items.get(item_id)
                if existing is None or generated_at >= existing['generated_at']:
                    verified_items[item_id] = {
                        'content_hash': current_hash,
                        'generated_at': generated_at,
                        'ai_summary': True,
                        'points': verified_points,
                    }

    ordered_ids = sorted(verified_items.keys())
    payload = {
        'schema': SITE_DATA_SCHEMA,
        'built_at': stamp.get('built_at'),
        'publication_id': publication.get('publication_id'),
        'items': {iid: verified_items[iid] for iid in ordered_ids},
    }
    out_path = data_dir / 'longform-points.json'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    stats['published'] = len(ordered_ids)
    stats['item_ids'] = ordered_ids
    return stats
