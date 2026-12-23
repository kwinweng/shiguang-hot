"""Standalone single-user persistent favorites vault backend (item:925 L1)."""
from __future__ import annotations

from .auth import AuthManager, write_owner_file
from .config import API_PREFIX, FavConfig
from .db import DiskGuardError, FavDatabase, PermissionCheckError
from .export_zip import stream_export_zip
from .http_app import FavApplication, make_tcp_server, make_unix_server
from .media import parse_image_header, sanitize_http_url, validate_media_rel
from .service import FavService
from .site_reader import SiteReader

__all__ = [
    'API_PREFIX',
    'AuthManager',
    'DiskGuardError',
    'FavApplication',
    'FavConfig',
    'FavDatabase',
    'FavService',
    'PermissionCheckError',
    'SiteReader',
    'make_tcp_server',
    'make_unix_server',
    'parse_image_header',
    'sanitize_http_url',
    'stream_export_zip',
    'validate_media_rel',
    'write_owner_file',
]
