"""0-Token、零外网、100% 只读的月度源价值审计（L4-Audit）。

只读 `rebang/contract/channels.json`、`rebang/contract/bloggers.json`、公开 `health.json`、
`var/rebang/archive/` 近 30 天公开归档与可选 `var/rebang/events-shadow/` 引用计数，
原子输出 `source-audit-YYYY-MM.md`（阿欢决策卡）与 `source-audit-YYYY-MM.json`，
绝不改写任何配置文件、不碰 `tg.db`、不读凭据、不发起网络请求。
"""
from .source_value import (
    AUDIT_SCHEMA,
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_BLOGGERS_PATH,
    DEFAULT_CHANNELS_PATH,
    DEFAULT_EVENTS_SHADOW_DIR,
    DEFAULT_HEALTH_PATH,
    DEFAULT_OUT_DIR,
    STALE_DAYS_THRESHOLD,
    T3_LOW_OUTPUT_MAX_ITEMS,
    TIER_LABELS,
    WINDOW_DAYS,
    audit_sources,
    classify_source_tier,
    render_markdown,
    write_audit_reports,
)

__all__ = [
    'AUDIT_SCHEMA',
    'DEFAULT_ARCHIVE_DIR',
    'DEFAULT_BLOGGERS_PATH',
    'DEFAULT_CHANNELS_PATH',
    'DEFAULT_EVENTS_SHADOW_DIR',
    'DEFAULT_HEALTH_PATH',
    'DEFAULT_OUT_DIR',
    'STALE_DAYS_THRESHOLD',
    'T3_LOW_OUTPUT_MAX_ITEMS',
    'TIER_LABELS',
    'WINDOW_DAYS',
    'audit_sources',
    'classify_source_tier',
    'render_markdown',
    'write_audit_reports',
]
