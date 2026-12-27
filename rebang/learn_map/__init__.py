"""拾光资讯 `#/learn` 离线学习地图生成器、双层忠实度门禁、共享试跑账本与冻结投影接口。

Keep package `__init__.py` lightweight (lazy/stdlib-safe imports) so `python3 -I -B -m rebang.learn_map`
and `python3 -I -B -m rebang.learn_map._worker` execute their fast paths without importing heavy modules.
"""
from __future__ import annotations

from typing import Any

from rebang.learn_map.schema import (
    ALLOW_DEEPSEEK_FALLBACK,
    ARTICLE_WINDOW_DAYS,
    BEIJING,
    CACHE_RECORD_SCHEMA,
    FIXED_SUBTOPIC_IDS,
    FIXED_SUBTOPIC_NAMES,
    FIXED_SUBTOPICS,
    FORBIDDEN_OUTPUT_KEYS,
    ISSUE_ARCHIVE_SCHEMA,
    LEDGER_SCHEMA,
    MAX_RETRIES,
    MODEL,
    PRIVATE_SUGGESTIONS_SCHEMA,
    PROMPT_VERSION,
    PUBLIC_AI_FORBIDDEN_TERMS,
    QUOTE_FORBIDDEN_INTERNAL_TERMS,
    REASONING_EFFORT,
    SITE_DATA_SCHEMA,
    TRIAL_END,
    TRIAL_END_ISO,
    TRIAL_FIRST_DATE,
    TRIAL_ID,
    TRIAL_LAST_DATE,
    TRIAL_START,
    TRIAL_START_ISO,
    VERIFY_VERSION,
    SafePathError,
    StrictJSONError,
    contains_forbidden_output_keys,
    is_trial_expired,
    is_within_trial_window,
    parse_aware_iso,
    strict_json_loads,
    validate_public_https_url,
    within_trial_article_window,
)

__all__ = [
    'ALLOW_DEEPSEEK_FALLBACK',
    'ARTICLE_WINDOW_DAYS',
    'BEIJING',
    'CACHE_RECORD_SCHEMA',
    'DEFAULT_ARCHIVE_DIR',
    'DEFAULT_ENABLED_PATH',
    'DEFAULT_LATEST_ISSUE_PATH',
    'DEFAULT_LOG_PATH',
    'DEFAULT_PRIVATE_DIR',
    'DEFAULT_SITE_DATA_DIR',
    'FIXED_SUBTOPICS',
    'FIXED_SUBTOPIC_IDS',
    'FIXED_SUBTOPIC_NAMES',
    'FORBIDDEN_OUTPUT_KEYS',
    'ISSUE_ARCHIVE_SCHEMA',
    'LEDGER_SCHEMA',
    'MAX_RETRIES',
    'MODEL',
    'PRIVATE_SUGGESTIONS_SCHEMA',
    'PROMPT_VERSION',
    'PUBLIC_AI_FORBIDDEN_TERMS',
    'QUOTE_FORBIDDEN_INTERNAL_TERMS',
    'REASONING_EFFORT',
    'SITE_DATA_SCHEMA',
    'TRIAL_END',
    'TRIAL_END_ISO',
    'TRIAL_FIRST_DATE',
    'TRIAL_ID',
    'TRIAL_LAST_DATE',
    'TRIAL_START',
    'TRIAL_START_ISO',
    'VERIFY_VERSION',
    'LedgerCorruptedError',
    'PrivateIsolationError',
    'RunLockBusyError',
    'SafePathError',
    'StrictJSONError',
    'contains_forbidden_output_keys',
    'is_enabled',
    'is_enabled_file',
    'is_trial_expired',
    'is_within_trial_window',
    'parse_aware_iso',
    'run_learn_map',
    'strict_json_loads',
    'validate_public_https_url',
    'within_trial_article_window',
    'write_learn_map_site_data',
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    'DEFAULT_ARCHIVE_DIR': ('rebang.learn_map.generate', 'DEFAULT_ARCHIVE_DIR'),
    'DEFAULT_ENABLED_PATH': ('rebang.learn_map.generate', 'DEFAULT_ENABLED_PATH'),
    'DEFAULT_LATEST_ISSUE_PATH': ('rebang.learn_map.generate', 'DEFAULT_LATEST_ISSUE_PATH'),
    'DEFAULT_LOG_PATH': ('rebang.learn_map.generate', 'DEFAULT_LOG_PATH'),
    'DEFAULT_PRIVATE_DIR': ('rebang.learn_map.generate', 'DEFAULT_PRIVATE_DIR'),
    'DEFAULT_SITE_DATA_DIR': ('rebang.learn_map.generate', 'DEFAULT_SITE_DATA_DIR'),
    'PrivateIsolationError': ('rebang.learn_map.generate', 'PrivateIsolationError'),
    'is_enabled': ('rebang.learn_map.generate', 'is_enabled'),
    'is_enabled_file': ('rebang.learn_map.generate', 'is_enabled_file'),
    'run_learn_map': ('rebang.learn_map.generate', 'run_learn_map'),
    'write_learn_map_site_data': ('rebang.learn_map.generate', 'write_learn_map_site_data'),
    'LedgerCorruptedError': ('rebang.learn_map.ledger', 'LedgerCorruptedError'),
    'RunLockBusyError': ('rebang.learn_map.ledger', 'RunLockBusyError'),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
    mod_name, attr_name = target
    import importlib
    mod = importlib.import_module(mod_name)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val
