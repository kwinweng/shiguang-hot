"""Configuration for the standalone single-user favorites vault backend (item:925).

Strictly Python 3.10+ standard library only (DO runtime: Ubuntu 22.04.5 LTS / Python 3.10.12).
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

API_PREFIX = '/api/fav/v1'
DEFAULT_ALLOWED_ORIGINS = ('https://news.kwinweng.com',)
DEFAULT_COOKIE_NAME = '__Host-sg_fav'

# Locked DO disk & media baselines from docs/fav-contract.md §0 & §2.1
DEFAULT_STATIC_RESERVE_BYTES = int(2.5 * 1024 * 1024 * 1024)  # 2.5 GiB
DEFAULT_DB_CAP_BYTES = 512 * 1024 * 1024                      # 512 MiB
DEFAULT_MAX_MEDIA_TOTAL_BYTES = 2 * 1024 * 1024               # 2 MiB per snapshot (K2)
MAX_SINGLE_IMAGE_BYTES = 2 * 1024 * 1024                      # 2 MiB per image (media_blobs CHECK)
MAX_IMAGE_SIDE = 8192
MAX_IMAGE_PIXELS = 25_000_000

# Session & export ticket lifetimes
DEFAULT_IDLE_TTL_SECONDS = 30 * 86400   # 30 days
DEFAULT_ABS_TTL_SECONDS = 180 * 86400   # 180 days
DEFAULT_SESSION_TOUCH_INTERVAL_SECONDS = 300
DEFAULT_EXPORT_TICKET_TTL_SECONDS = 60

# Import & request limits
MAX_IMPORT_ITEMS = 2000
MAX_IMPORT_BODY_BYTES = 5 * 1024 * 1024
MAX_SAVE_BODY_BYTES = 512 * 1024
MAX_JSON_BODY_BYTES = 64 * 1024
MAX_SITE_JSON_BYTES = 16 * 1024 * 1024

# Password hashing & rate limiting (K7/B4: per-IP hard limit, global concurrency/backoff only, per-session re-auth limit)
DEFAULT_PBKDF2_ITERATIONS = 310_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
DEFAULT_RATE_WINDOW_SECONDS = 900
DEFAULT_RATE_LIMIT_PER_IP = 10
DEFAULT_RATE_LIMIT_GLOBAL = 60
DEFAULT_RATE_LIMIT_PER_SESSION = 10
DEFAULT_RATE_MAX_TRACKED_IPS = 4096
DEFAULT_MAX_AUTH_CONCURRENCY = 4
DEFAULT_GLOBAL_BACKOFF_SECONDS = 0.25

# Chunked import bounds (B5)
DEFAULT_IMPORT_BATCH_SIZE = 10
DEFAULT_IMPORT_BATCH_MAX_BYTES = 4 * 1024 * 1024

# Concurrency cap for 957 MiB RAM DO host
DEFAULT_MAX_CONCURRENT_REQUESTS = 16
DEFAULT_SOCKET_TIMEOUT_SECONDS = 30.0
DEFAULT_SOCKET_MODE = 0o660
DEFAULT_TREE_ENOENT_SETTLE_SECONDS = 0.05


@dataclass(frozen=True)
class FavConfig:
    """Immutable runtime configuration for the favorites vault service."""

    db_path: Path
    auth_path: Path
    site_root: Path
    site_prev_root: Path | None = None
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
    cookie_name: str = DEFAULT_COOKIE_NAME
    cookie_secure: bool = True
    static_reserve_bytes: int = DEFAULT_STATIC_RESERVE_BYTES
    db_cap_bytes: int = DEFAULT_DB_CAP_BYTES
    max_media_total_bytes: int = DEFAULT_MAX_MEDIA_TOTAL_BYTES
    idle_ttl_seconds: int = DEFAULT_IDLE_TTL_SECONDS
    abs_ttl_seconds: int = DEFAULT_ABS_TTL_SECONDS
    session_touch_interval_seconds: int = DEFAULT_SESSION_TOUCH_INTERVAL_SECONDS
    export_ticket_ttl_seconds: int = DEFAULT_EXPORT_TICKET_TTL_SECONDS
    pbkdf2_iterations: int = DEFAULT_PBKDF2_ITERATIONS
    rate_window_seconds: int = DEFAULT_RATE_WINDOW_SECONDS
    rate_limit_per_ip: int = DEFAULT_RATE_LIMIT_PER_IP
    rate_limit_global: int = DEFAULT_RATE_LIMIT_GLOBAL
    rate_limit_per_session: int = DEFAULT_RATE_LIMIT_PER_SESSION
    rate_max_tracked_ips: int = DEFAULT_RATE_MAX_TRACKED_IPS
    max_auth_concurrency: int = DEFAULT_MAX_AUTH_CONCURRENCY
    global_backoff_seconds: float = DEFAULT_GLOBAL_BACKOFF_SECONDS
    import_batch_size: int = DEFAULT_IMPORT_BATCH_SIZE
    import_batch_max_bytes: int = DEFAULT_IMPORT_BATCH_MAX_BYTES
    enforce_permissions: bool = True
    trust_real_ip_header: bool = True
    max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS
    socket_timeout_seconds: float = DEFAULT_SOCKET_TIMEOUT_SECONDS
    socket_mode: int = DEFAULT_SOCKET_MODE
    tree_enoent_settle_seconds: float = DEFAULT_TREE_ENOENT_SETTLE_SECONDS
    now_fn: Callable[[], float] = field(default=time.time, repr=False, compare=False)
    free_bytes_fn: Callable[[Path], int] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.cookie_name or any(ch in self.cookie_name for ch in '; \r\n\t='):
            raise ValueError('invalid cookie_name')
        if self.cookie_name.startswith('__Host-') and not self.cookie_secure:
            raise ValueError('__Host- cookies require cookie_secure=True')
        if not self.allowed_origins:
            raise ValueError('allowed_origins must not be empty')
        if self.static_reserve_bytes < 0 or self.db_cap_bytes <= 0:
            raise ValueError('invalid disk guard thresholds')
        if self.max_media_total_bytes < 0:
            raise ValueError('max_media_total_bytes must be non-negative')
        if self.idle_ttl_seconds <= 0 or self.abs_ttl_seconds <= 0:
            raise ValueError('session TTLs must be positive')
        if self.export_ticket_ttl_seconds <= 0:
            raise ValueError('export_ticket_ttl_seconds must be positive')
        if self.pbkdf2_iterations < 10_000:
            raise ValueError('pbkdf2_iterations too low')
