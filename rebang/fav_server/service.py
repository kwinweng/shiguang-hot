"""Core business service implementing all /api/fav/v1 contract operations (item:925)."""
from __future__ import annotations

import base64
import json
import re
import secrets
import sqlite3
from typing import Any

from .auth import AuthManager, SessionInfo
from .config import API_PREFIX, MAX_IMPORT_ITEMS, FavConfig
from .db import DiskGuardError, FavDatabase, parse_iso_ts, utc_iso
from .media import sanitize_http_url
from .site_reader import CapturedSnapshot, SiteReader

_FAV_ID_RE = re.compile(r'^fav_[0-9a-f]{24}$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_HOT_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_ALLOWED_SAVE_TYPES = frozenset(('news', 'post', 'hot'))


def _clean_text(value: object, *, max_len: int = 1024) -> str:
    if not isinstance(value, str):
        return ''
    return value.strip()[:max_len]


def _normalize_iso_or_none(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()[:64]
    try:
        parse_iso_ts(text)
    except ValueError:
        return None
    return text


def _validate_op_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 128:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    return cleaned


def _encode_cursor(updated_at: str, favorite_id: str) -> str:
    raw = json.dumps({'u': updated_at, 'id': favorite_id}, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _decode_cursor(token: str) -> tuple[str, str] | None:
    if not isinstance(token, str) or not token or len(token) > 256:
        return None
    try:
        padded = token + '=' * (-len(token) % 4)
        obj = json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    u = obj.get('u')
    fid = obj.get('id')
    if not isinstance(u, str) or not u or not isinstance(fid, str) or not _FAV_ID_RE.fullmatch(fid):
        return None
    return (u, fid)


def _sanitize_fallback_card(
    item_type: str,
    item_id: str,
    canonical_url: str,
    card: dict[str, object],
) -> tuple[dict[str, object], dict[str, str], str]:
    """Sanitize client-provided fallback card into strictly plain-text structured snapshot."""
    title = _clean_text(card.get('title'), max_len=1024)
    summary = _clean_text(card.get('summary'), max_len=4096)
    source_id = _clean_text(card.get('source_id'), max_len=128)
    source_name = _clean_text(card.get('source_name'), max_len=256)
    published_at = _clean_text(card.get('published_at'), max_len=64)
    channel = _clean_text(card.get('channel'), max_len=64)
    lang = _clean_text(card.get('lang'), max_len=32)
    platform = _clean_text(card.get('platform'), max_len=64)
    author_name = _clean_text(card.get('author_name'), max_len=256)
    author_handle = _clean_text(card.get('author_handle'), max_len=128)
    card_url = sanitize_http_url(card.get('url'))
    resolved_url = canonical_url or card_url

    translated = bool(card.get('translated'))
    translation: dict[str, str] | None = None
    if translated and isinstance(card.get('translation'), dict):
        tr = card['translation']
        translation = {
            'title': _clean_text(tr.get('title'), max_len=1024),
            'summary': _clean_text(tr.get('summary'), max_len=4096),
            'label': _clean_text(tr.get('label'), max_len=64),
        }

    if not title and translation and translation['title']:
        title = translation['title']
    if not summary and translation and translation['summary']:
        summary = translation['summary']

    payload: dict[str, object] = {
        'schema': 'rebang.fav-snapshot/1',
        'item_type': item_type,
        'item_id': item_id,
        'canonical_url': resolved_url,
        'channel': channel,
        'title': title,
        'summary': summary,
        'body': '',
        'blocks': [],
        'lang': lang,
        'translated': translated,
    }
    if translation is not None:
        payload['translation'] = translation

    meta_fields = {
        'title': title or summary[:160],
        'source_id': source_id,
        'source_name': source_name,
        'platform': platform,
        'author_name': author_name,
        'author_handle': author_handle,
        'published_at': published_at,
        'time_kind': 'published' if published_at else '',
    }
    return payload, meta_fields, resolved_url


def _is_legacy_hot_entry(entry: dict[str, object]) -> bool:
    if entry.get('hot') is True or entry.get('item_type') == 'hot':
        return True
    ident = entry.get('id')
    return isinstance(ident, str) and ident.startswith(('hot-', 'hot:'))


class FavService:
    """Stateless-per-request business logic over FavDatabase, AuthManager, and SiteReader."""

    def __init__(self, config: FavConfig, db: FavDatabase, auth: AuthManager, site_reader: SiteReader) -> None:
        self.config = config
        self.db = db
        self.auth = auth
        self.site_reader = site_reader

    def _now_iso(self) -> str:
        return utc_iso(self.config.now_fn())

    def _check_op_id(self, conn: sqlite3.Connection, op_id: str, expected_op_type: str) -> tuple[int, dict[str, Any]] | None:
        row = conn.execute(
            'SELECT op_type, status_code, result_json FROM ops WHERE op_id = ?',
            (op_id,),
        ).fetchone()
        if row is None:
            return None
        if str(row['op_type']) != expected_op_type:
            return (409, {'error': 'OP_ID_CONFLICT', 'message': 'op_id already used for a different operation'})
        return (int(row['status_code']), json.loads(str(row['result_json'])))

    def _record_op(
        self,
        conn: sqlite3.Connection,
        op_id: str,
        op_type: str,
        favorite_id: str | None,
        status_code: int,
        result: dict[str, Any],
        now_iso: str,
    ) -> None:
        conn.execute(
            'INSERT INTO ops (op_id, op_type, favorite_id, status_code, result_json, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (op_id, op_type, favorite_id, status_code, json.dumps(result, ensure_ascii=False, separators=(',', ':')), now_iso),
        )

    def _insert_captured_snapshot(
        self,
        conn: sqlite3.Connection,
        *,
        favorite_id: str,
        snapshot_seq: int,
        captured: CapturedSnapshot,
        capture_source_override: str | None,
        now_iso: str,
    ) -> str:
        snapshot_id = 'snap_' + secrets.token_hex(12)
        for blob in captured.blobs:
            conn.execute(
                'INSERT OR IGNORE INTO media_blobs (sha256, mime, byte_size, width, height, data, created_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (blob.sha256, blob.mime, blob.byte_size, blob.width, blob.height, blob.data, now_iso),
            )
        conn.execute(
            """
            INSERT INTO snapshots (
              snapshot_id, favorite_id, snapshot_seq, is_current, capture_source,
              completeness, orig_status, media_saved_count, media_total_count,
              publication_id, blogger_revision, captured_at,
              title, source_id, source_name, platform, author_name, author_handle,
              published_at, time_kind, payload_json
            ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot_id,
                favorite_id,
                snapshot_seq,
                capture_source_override or captured.capture_source,
                captured.completeness,
                captured.orig_status,
                captured.media_saved_count,
                captured.media_total_count,
                captured.publication_id,
                captured.blogger_revision,
                now_iso,
                captured.title,
                captured.source_id,
                captured.source_name,
                captured.platform,
                captured.author_name,
                captured.author_handle,
                captured.published_at,
                captured.time_kind,
                json.dumps(captured.payload, ensure_ascii=False, separators=(',', ':')),
            ),
        )
        for mref in captured.media_refs:
            conn.execute(
                """
                INSERT INTO snapshot_media (
                  snapshot_id, ord, role, block_index, blob_sha256, caption, orig_safe_url, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    mref.ord,
                    mref.role,
                    mref.block_index,
                    mref.blob_sha256,
                    mref.caption,
                    mref.orig_safe_url,
                    mref.status,
                ),
            )
        return snapshot_id

    def _favorite_summary_row(self, conn: sqlite3.Connection, favorite_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT
              f.favorite_id, f.item_type, f.item_id, f.canonical_url, f.state, f.rev,
              f.saved_at, f.saved_at_kind, f.updated_at, f.trashed_at, f.backfilled_at,
              s.snapshot_id, s.snapshot_seq, s.capture_source, s.completeness, s.orig_status,
              s.media_saved_count, s.media_total_count, s.captured_at,
              s.title, s.source_id, s.source_name, s.platform,
              s.author_name, s.author_handle, s.published_at, s.time_kind
            FROM favorites f
            JOIN snapshots s ON s.favorite_id = f.favorite_id AND s.is_current = 1
            WHERE f.favorite_id = ?
            """,
            (favorite_id,),
        ).fetchone()
        if row is None:
            return None
        return dict(row)

    # ---------- Auth ----------

    def auth_status(self, session: SessionInfo | None) -> tuple[int, dict[str, Any]]:
        if session is None:
            return (200, {'authenticated': False})
        with self.db.read_connection() as conn:
            server_rev = self.db.get_server_rev(conn)
            last_backup_at = self.db.get_meta(conn, 'last_local_backup_at')
        disk = self.db.disk_guard_status()
        return (200, {
            'authenticated': True,
            'server_rev': server_rev,
            'last_local_backup_at': last_backup_at,
            'disk_guard': disk,
        })

    def auth_login(
        self,
        body: dict[str, Any],
        *,
        client_ip: str,
        existing_token: str | None = None,
    ) -> tuple[int, dict[str, Any], str | None]:
        if self.auth.check_rate_limit(client_ip):
            return (429, {'error': 'RATE_LIMITED', 'message': 'too many failed attempts'}, None)
        password = body.get('password')
        device_label = body.get('device_label', 'browser')
        if not isinstance(password, str) or not self.auth.verify_owner_password(password):
            self.auth.record_auth_failure(client_ip)
            return (401, {'error': 'AUTH_FAILED', 'message': 'authentication failed'}, None)
        try:
            token, session = self.auth.create_session(str(device_label), replace_token=existing_token)
        except DiskGuardError as exc:
            return (507, {'error': 'DISK_GUARD_ACTIVE', 'reason': exc.reason, 'disk_guard': exc.details}, None)
        with self.db.read_connection() as conn:
            server_rev = self.db.get_server_rev(conn)
        cookie_hdr = self.auth.format_cookie(token, clear=False)
        return (200, {
            'authenticated': True,
            'device_label': session.device_label,
            'idle_exp_at': session.idle_exp_at,
            'abs_exp_at': session.abs_exp_at,
            'server_rev': server_rev,
        }, cookie_hdr)

    def auth_logout(self, session: SessionInfo) -> tuple[int, dict[str, Any], str]:
        self.auth.revoke_session(session.token_sha256)
        return (200, {'authenticated': False, 'revoked': True}, self.auth.format_cookie('', clear=True))

    def auth_revoke_all(self, session: SessionInfo, body: dict[str, Any], *, client_ip: str) -> tuple[int, dict[str, Any], str | None]:
        del session
        if self.auth.check_rate_limit(client_ip):
            return (429, {'error': 'RATE_LIMITED', 'message': 'too many failed attempts'}, None)
        password = body.get('password')
        if not isinstance(password, str) or not self.auth.verify_owner_password(password):
            self.auth.record_auth_failure(client_ip)
            return (401, {'error': 'AUTH_FAILED', 'message': 'authentication failed'}, None)
        revoked_count = self.auth.revoke_all_sessions()
        return (200, {
            'authenticated': False,
            'revoked_count': revoked_count,
        }, self.auth.format_cookie('', clear=True))

    # ---------- State ----------

    def get_state(self) -> tuple[int, dict[str, Any]]:
        with self.db.read_connection() as conn:
            server_rev = self.db.get_server_rev(conn)
            rows = conn.execute(
                """
                SELECT
                  f.favorite_id, f.item_type, f.item_id, f.canonical_url,
                  f.state, f.rev, s.completeness
                FROM favorites f
                JOIN snapshots s ON s.favorite_id = f.favorite_id AND s.is_current = 1
                ORDER BY f.updated_at DESC, f.favorite_id DESC
                """
            ).fetchall()
        items = [
            {
                'favorite_id': str(r['favorite_id']),
                'item_type': str(r['item_type']),
                'item_id': str(r['item_id']),
                'canonical_url': str(r['canonical_url'] or ''),
                'state': str(r['state']),
                'rev': int(r['rev']),
                'completeness': str(r['completeness']),
            }
            for r in rows
        ]
        return (200, {'server_rev': server_rev, 'items': items})

    # ---------- Ops: save / refill / trash / restore ----------

    def op_save(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        op_id = _validate_op_id(body.get('op_id'))
        if op_id is None:
            return (400, {'error': 'INVALID_OP_ID', 'message': 'op_id is required'})
        item_type = body.get('item_type')
        if item_type not in _ALLOWED_SAVE_TYPES:
            return (400, {'error': 'INVALID_ITEM_TYPE', 'message': 'item_type must be news, post, or hot'})
        item_id = _clean_text(body.get('item_id'), max_len=256)
        if not item_id:
            return (400, {'error': 'INVALID_ITEM_ID', 'message': 'item_id is required'})

        canonical_url = sanitize_http_url(body.get('canonical_url'))
        if item_type == 'hot' and not canonical_url:
            return (400, {'error': 'INVALID_URL', 'message': 'hot item requires valid http(s) canonical_url'})

        hot_date_raw = body.get('hot_date')
        hot_date: str | None = None
        if hot_date_raw is not None and hot_date_raw != '':
            if not isinstance(hot_date_raw, str) or not _HOT_DATE_RE.fullmatch(hot_date_raw.strip()):
                return (400, {'error': 'INVALID_HOT_DATE', 'message': 'hot_date must be YYYY-MM-DD'})
            hot_date = hot_date_raw.strip()

        fallback_card = body.get('fallback_card')
        if fallback_card is not None and not isinstance(fallback_card, dict):
            return (400, {'error': 'INVALID_FALLBACK_CARD', 'message': 'fallback_card must be an object'})

        # Step 1: fast read check for op_id idempotency or existing item
        with self.db.read_connection() as conn:
            replay = self._check_op_id(conn, op_id, 'save')
            if replay is not None:
                return replay
            existing = self._lookup_favorite_row(conn, item_type, item_id, canonical_url)
            if existing is not None:
                if existing['state'] == 'trashed':
                    return (409, {
                        'error': 'IN_TRASH',
                        'favorite_id': str(existing['favorite_id']),
                        'rev': int(existing['rev']),
                        'state': 'trashed',
                        'trashed_at': existing['trashed_at'],
                    })
                summary = self._favorite_summary_row(conn, str(existing['favorite_id']))
                server_rev = self.db.get_server_rev(conn)
                if summary is not None:
                    result = self._build_save_response(summary, server_rev=server_rev, already_saved=True)
                    # Record op_id for idempotent replay if writable (disk guard checked)
                    try:
                        with self.db.write_transaction(check_disk_guard=True) as wconn:
                            again = self._check_op_id(wconn, op_id, 'save')
                            if again is not None:
                                return again
                            self._record_op(wconn, op_id, 'save', str(existing['favorite_id']), 200, result, self._now_iso())
                    except DiskGuardError as exc:
                        return (507, {'error': 'DISK_GUARD_ACTIVE', 'reason': exc.reason, 'disk_guard': exc.details})
                    return (200, result)

        # Step 2: read from site_live / site_prev outside SQLite write lock
        now_iso = self._now_iso()
        if item_type == 'hot':
            captured = self.site_reader.read_hot_item(item_id, canonical_url, hot_date=hot_date, now_iso=now_iso)
        else:
            captured = self.site_reader.read_item(item_id, now_iso=now_iso)

        if captured is None and fallback_card is None:
            return (410, {'error': 'NOT_IN_SITE', 'message': 'item not found in current or previous site tree'})

        # Step 3: short atomic write transaction (re-verifying idempotency & uniqueness)
        try:
            with self.db.write_transaction(check_disk_guard=True) as conn:
                replay = self._check_op_id(conn, op_id, 'save')
                if replay is not None:
                    return replay
                existing = self._lookup_favorite_row(conn, item_type, item_id, canonical_url)
                if existing is not None:
                    if existing['state'] == 'trashed':
                        return (409, {
                            'error': 'IN_TRASH',
                            'favorite_id': str(existing['favorite_id']),
                            'rev': int(existing['rev']),
                            'state': 'trashed',
                            'trashed_at': existing['trashed_at'],
                        })
                    summary = self._favorite_summary_row(conn, str(existing['favorite_id']))
                    assert summary is not None
                    result = self._build_save_response(summary, server_rev=self.db.get_server_rev(conn), already_saved=True)
                    self._record_op(conn, op_id, 'save', str(existing['favorite_id']), 200, result, now_iso)
                    return (200, result)

                fav_id = 'fav_' + secrets.token_hex(12)
                if captured is not None:
                    final_item_type = captured.item_type
                    final_url = captured.canonical_url or canonical_url
                    conn.execute(
                        """
                        INSERT INTO favorites (
                          favorite_id, item_type, item_id, canonical_url, state, rev,
                          saved_at, saved_at_kind, updated_at, trashed_at, backfilled_at
                        ) VALUES (?, ?, ?, ?, 'active', 1, ?, 'exact', ?, NULL, NULL)
                        """,
                        (fav_id, final_item_type, item_id, final_url, now_iso, now_iso),
                    )
                    self._insert_captured_snapshot(
                        conn,
                        favorite_id=fav_id,
                        snapshot_seq=1,
                        captured=captured,
                        capture_source_override=None,
                        now_iso=now_iso,
                    )
                else:
                    assert fallback_card is not None
                    payload, meta_fields, resolved_url = _sanitize_fallback_card(
                        item_type, item_id, canonical_url, fallback_card
                    )
                    if item_type == 'hot' and not resolved_url:
                        return (400, {'error': 'INVALID_URL', 'message': 'hot item requires valid canonical_url'})
                    completeness = 'link_only' if item_type == 'hot' else 'legacy_card'
                    conn.execute(
                        """
                        INSERT INTO favorites (
                          favorite_id, item_type, item_id, canonical_url, state, rev,
                          saved_at, saved_at_kind, updated_at, trashed_at, backfilled_at
                        ) VALUES (?, ?, ?, ?, 'active', 1, ?, 'exact', ?, NULL, NULL)
                        """,
                        (fav_id, item_type, item_id, resolved_url, now_iso, now_iso),
                    )
                    snap_id = 'snap_' + secrets.token_hex(12)
                    conn.execute(
                        """
                        INSERT INTO snapshots (
                          snapshot_id, favorite_id, snapshot_seq, is_current, capture_source,
                          completeness, orig_status, media_saved_count, media_total_count,
                          publication_id, blogger_revision, captured_at,
                          title, source_id, source_name, platform, author_name, author_handle,
                          published_at, time_kind, payload_json
                        ) VALUES (?, ?, 1, 1, 'client_card_unverified', ?, 'not_applicable', 0, 0, NULL, NULL, ?,
                                  ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            snap_id,
                            fav_id,
                            completeness,
                            now_iso,
                            meta_fields['title'],
                            meta_fields['source_id'],
                            meta_fields['source_name'],
                            meta_fields['platform'],
                            meta_fields['author_name'],
                            meta_fields['author_handle'],
                            meta_fields['published_at'],
                            meta_fields['time_kind'],
                            json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                        ),
                    )

                server_rev = self.db.bump_server_rev(conn)
                summary = self._favorite_summary_row(conn, fav_id)
                assert summary is not None
                result = self._build_save_response(summary, server_rev=server_rev, already_saved=False)
                self._record_op(conn, op_id, 'save', fav_id, 200, result, now_iso)
                return (200, result)
        except DiskGuardError as exc:
            return (507, {'error': 'DISK_GUARD_ACTIVE', 'reason': exc.reason, 'disk_guard': exc.details})

    def _lookup_favorite_row(
        self, conn: sqlite3.Connection, item_type: str, item_id: str, canonical_url: str
    ) -> sqlite3.Row | None:
        if item_type == 'hot':
            return conn.execute(
                "SELECT * FROM favorites WHERE item_type = 'hot' AND item_id = ? AND canonical_url = ?",
                (item_id, canonical_url),
            ).fetchone()
        return conn.execute(
            "SELECT * FROM favorites WHERE item_type != 'hot' AND item_id = ?",
            (item_id,),
        ).fetchone()

    def _build_save_response(self, summary: dict[str, Any], *, server_rev: int, already_saved: bool) -> dict[str, Any]:
        return {
            'favorite_id': summary['favorite_id'],
            'item_type': summary['item_type'],
            'item_id': summary['item_id'],
            'canonical_url': summary['canonical_url'],
            'state': summary['state'],
            'rev': int(summary['rev']),
            'snapshot_seq': int(summary['snapshot_seq']),
            'capture_source': summary['capture_source'],
            'completeness': summary['completeness'],
            'orig_status': summary['orig_status'],
            'media_saved_count': int(summary['media_saved_count']),
            'media_total_count': int(summary['media_total_count']),
            'title': summary['title'],
            'captured_at': summary['captured_at'],
            'already_saved': already_saved,
            'server_rev': server_rev,
        }

    def op_refill(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        op_id = _validate_op_id(body.get('op_id'))
        if op_id is None:
            return (400, {'error': 'INVALID_OP_ID', 'message': 'op_id is required'})
        favorite_id = _clean_text(body.get('favorite_id'), max_len=64)
        if not _FAV_ID_RE.fullmatch(favorite_id):
            return (400, {'error': 'INVALID_FAVORITE_ID', 'message': 'invalid favorite_id'})
        expected_rev = body.get('expected_rev')
        if not isinstance(expected_rev, int) or isinstance(expected_rev, bool) or expected_rev < 1:
            return (400, {'error': 'INVALID_EXPECTED_REV', 'message': 'expected_rev must be a positive integer'})

        with self.db.read_connection() as conn:
            replay = self._check_op_id(conn, op_id, 'refill')
            if replay is not None:
                return replay
            summary = self._favorite_summary_row(conn, favorite_id)
            if summary is None:
                return (404, {'error': 'NOT_FOUND', 'message': 'favorite not found'})
            if summary['state'] != 'active':
                return (409, {
                    'error': 'IN_TRASH',
                    'favorite_id': favorite_id,
                    'state': summary['state'],
                    'rev': int(summary['rev']),
                })
            if int(summary['rev']) != expected_rev:
                return (409, {
                    'error': 'REV_CONFLICT',
                    'favorite_id': favorite_id,
                    'state': summary['state'],
                    'rev': int(summary['rev']),
                    'updated_at': summary['updated_at'],
                })
            if summary['completeness'] != 'body_pending':
                return (409, {
                    'error': 'NOT_BODY_PENDING',
                    'favorite_id': favorite_id,
                    'completeness': summary['completeness'],
                    'rev': int(summary['rev']),
                })
            item_id = str(summary['item_id'])

        now_iso = self._now_iso()
        captured = self.site_reader.read_item(item_id, now_iso=now_iso)
        if captured is None:
            return (410, {'error': 'NOT_IN_SITE', 'message': 'item not found in current or previous site tree'})
        if captured.completeness == 'body_pending':
            return (409, {'error': 'STILL_BODY_PENDING', 'message': 'translated full body is not available yet'})

        try:
            with self.db.write_transaction(check_disk_guard=True) as conn:
                replay = self._check_op_id(conn, op_id, 'refill')
                if replay is not None:
                    return replay
                summary = self._favorite_summary_row(conn, favorite_id)
                if summary is None:
                    return (404, {'error': 'NOT_FOUND', 'message': 'favorite not found'})
                if summary['state'] != 'active':
                    return (409, {
                        'error': 'IN_TRASH',
                        'favorite_id': favorite_id,
                        'state': summary['state'],
                        'rev': int(summary['rev']),
                    })
                if int(summary['rev']) != expected_rev:
                    return (409, {
                        'error': 'REV_CONFLICT',
                        'favorite_id': favorite_id,
                        'state': summary['state'],
                        'rev': int(summary['rev']),
                        'updated_at': summary['updated_at'],
                    })
                if summary['completeness'] != 'body_pending':
                    return (409, {
                        'error': 'NOT_BODY_PENDING',
                        'favorite_id': favorite_id,
                        'completeness': summary['completeness'],
                        'rev': int(summary['rev']),
                    })

                next_seq = int(summary['snapshot_seq']) + 1
                conn.execute(
                    'UPDATE snapshots SET is_current = 0 WHERE favorite_id = ? AND is_current = 1',
                    (favorite_id,),
                )
                self._insert_captured_snapshot(
                    conn,
                    favorite_id=favorite_id,
                    snapshot_seq=next_seq,
                    captured=captured,
                    capture_source_override=None,
                    now_iso=now_iso,
                )
                new_rev = expected_rev + 1
                conn.execute(
                    'UPDATE favorites SET rev = ?, updated_at = ?, backfilled_at = ? WHERE favorite_id = ?',
                    (new_rev, now_iso, now_iso, favorite_id),
                )
                server_rev = self.db.bump_server_rev(conn)
                updated = self._favorite_summary_row(conn, favorite_id)
                assert updated is not None
                result = {
                    'favorite_id': favorite_id,
                    'state': updated['state'],
                    'rev': int(updated['rev']),
                    'snapshot_seq': int(updated['snapshot_seq']),
                    'capture_source': updated['capture_source'],
                    'completeness': updated['completeness'],
                    'orig_status': updated['orig_status'],
                    'media_saved_count': int(updated['media_saved_count']),
                    'media_total_count': int(updated['media_total_count']),
                    'title': updated['title'],
                    'captured_at': updated['captured_at'],
                    'server_rev': server_rev,
                }
                self._record_op(conn, op_id, 'refill', favorite_id, 200, result, now_iso)
                return (200, result)
        except DiskGuardError as exc:
            return (507, {'error': 'DISK_GUARD_ACTIVE', 'reason': exc.reason, 'disk_guard': exc.details})

    def op_trash(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self._op_transition_state(body, target_state='trashed', op_type='trash')

    def op_restore(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self._op_transition_state(body, target_state='active', op_type='restore')

    def _op_transition_state(
        self, body: dict[str, Any], *, target_state: str, op_type: str
    ) -> tuple[int, dict[str, Any]]:
        op_id = _validate_op_id(body.get('op_id'))
        if op_id is None:
            return (400, {'error': 'INVALID_OP_ID', 'message': 'op_id is required'})
        favorite_id = _clean_text(body.get('favorite_id'), max_len=64)
        if not _FAV_ID_RE.fullmatch(favorite_id):
            return (400, {'error': 'INVALID_FAVORITE_ID', 'message': 'invalid favorite_id'})
        expected_rev = body.get('expected_rev')
        if not isinstance(expected_rev, int) or isinstance(expected_rev, bool) or expected_rev < 1:
            return (400, {'error': 'INVALID_EXPECTED_REV', 'message': 'expected_rev must be a positive integer'})

        now_iso = self._now_iso()
        try:
            with self.db.write_transaction(check_disk_guard=True) as conn:
                replay = self._check_op_id(conn, op_id, op_type)
                if replay is not None:
                    return replay
                row = conn.execute('SELECT * FROM favorites WHERE favorite_id = ?', (favorite_id,)).fetchone()
                if row is None:
                    return (404, {'error': 'NOT_FOUND', 'message': 'favorite not found'})
                cur_rev = int(row['rev'])
                cur_state = str(row['state'])
                if cur_rev != expected_rev:
                    return (409, {
                        'error': 'REV_CONFLICT',
                        'favorite_id': favorite_id,
                        'state': cur_state,
                        'rev': cur_rev,
                        'updated_at': str(row['updated_at']),
                        'trashed_at': row['trashed_at'],
                    })

                if cur_state == target_state:
                    server_rev = self.db.get_server_rev(conn)
                    result = {
                        'favorite_id': favorite_id,
                        'state': cur_state,
                        'rev': cur_rev,
                        'updated_at': str(row['updated_at']),
                        'trashed_at': row['trashed_at'],
                        'server_rev': server_rev,
                    }
                    self._record_op(conn, op_id, op_type, favorite_id, 200, result, now_iso)
                    return (200, result)

                new_rev = cur_rev + 1
                trashed_at = now_iso if target_state == 'trashed' else None
                conn.execute(
                    'UPDATE favorites SET state = ?, rev = ?, updated_at = ?, trashed_at = ? WHERE favorite_id = ?',
                    (target_state, new_rev, now_iso, trashed_at, favorite_id),
                )
                server_rev = self.db.bump_server_rev(conn)
                result = {
                    'favorite_id': favorite_id,
                    'state': target_state,
                    'rev': new_rev,
                    'updated_at': now_iso,
                    'trashed_at': trashed_at,
                    'server_rev': server_rev,
                }
                self._record_op(conn, op_id, op_type, favorite_id, 200, result, now_iso)
                return (200, result)
        except DiskGuardError as exc:
            return (507, {'error': 'DISK_GUARD_ACTIVE', 'reason': exc.reason, 'disk_guard': exc.details})

    # ---------- Read: items & media ----------

    def list_items(
        self, *, state: str = 'active', source: str = '', cursor: str = '', limit: int = 30
    ) -> tuple[int, dict[str, Any]]:
        if state not in ('active', 'trashed'):
            return (400, {'error': 'INVALID_STATE', 'message': 'state must be active or trashed'})
        if limit < 1 or limit > 100:
            return (400, {'error': 'INVALID_LIMIT', 'message': 'limit must be between 1 and 100'})

        cursor_tuple: tuple[str, str] | None = None
        if cursor:
            cursor_tuple = _decode_cursor(cursor)
            if cursor_tuple is None:
                return (400, {'error': 'INVALID_CURSOR', 'message': 'malformed cursor'})

        clauses = ['f.state = ?']
        params: list[object] = [state]
        if source:
            clauses.append('s.source_id = ?')
            params.append(source[:128])
        if cursor_tuple is not None:
            clauses.append('(f.updated_at < ? OR (f.updated_at = ? AND f.favorite_id < ?))')
            params.extend([cursor_tuple[0], cursor_tuple[0], cursor_tuple[1]])

        sql = f"""
            SELECT
              f.favorite_id, f.item_type, f.item_id, f.canonical_url, f.state, f.rev,
              f.saved_at, f.saved_at_kind, f.updated_at, f.trashed_at, f.backfilled_at,
              s.snapshot_seq, s.capture_source, s.completeness, s.orig_status,
              s.media_saved_count, s.media_total_count, s.captured_at,
              s.title, s.source_id, s.source_name, s.platform,
              s.author_name, s.author_handle, s.published_at, s.time_kind, s.payload_json
            FROM favorites f
            JOIN snapshots s ON s.favorite_id = f.favorite_id AND s.is_current = 1
            WHERE {' AND '.join(clauses)}
            ORDER BY f.updated_at DESC, f.favorite_id DESC
            LIMIT ?
        """
        params.append(limit + 1)

        with self.db.read_connection() as conn:
            server_rev = self.db.get_server_rev(conn)
            rows = conn.execute(sql, params).fetchall()

        has_more = len(rows) > limit
        page_rows = rows[:limit]
        items: list[dict[str, Any]] = []
        for r in page_rows:
            payload = json.loads(str(r['payload_json']))
            items.append({
                'favorite_id': str(r['favorite_id']),
                'item_type': str(r['item_type']),
                'item_id': str(r['item_id']),
                'canonical_url': str(r['canonical_url'] or ''),
                'state': str(r['state']),
                'rev': int(r['rev']),
                'saved_at': r['saved_at'],
                'saved_at_kind': str(r['saved_at_kind']),
                'updated_at': str(r['updated_at']),
                'trashed_at': r['trashed_at'],
                'backfilled_at': r['backfilled_at'],
                'snapshot_seq': int(r['snapshot_seq']),
                'capture_source': str(r['capture_source']),
                'completeness': str(r['completeness']),
                'orig_status': str(r['orig_status']),
                'media_saved_count': int(r['media_saved_count']),
                'media_total_count': int(r['media_total_count']),
                'captured_at': str(r['captured_at']),
                'title': str(r['title'] or ''),
                'summary': str(payload.get('summary') or ''),
                'source_id': str(r['source_id'] or ''),
                'source_name': str(r['source_name'] or ''),
                'platform': str(r['platform'] or ''),
                'author_name': str(r['author_name'] or ''),
                'author_handle': str(r['author_handle'] or ''),
                'published_at': str(r['published_at'] or ''),
                'time_kind': str(r['time_kind'] or ''),
            })

        next_cursor = None
        if has_more and page_rows:
            last = page_rows[-1]
            next_cursor = _encode_cursor(str(last['updated_at']), str(last['favorite_id']))

        return (200, {
            'items': items,
            'next_cursor': next_cursor,
            'server_rev': server_rev,
        })

    def get_item(self, favorite_id: str) -> tuple[int, dict[str, Any]]:
        if not _FAV_ID_RE.fullmatch(favorite_id):
            return (404, {'error': 'NOT_FOUND', 'message': 'favorite not found'})
        with self.db.read_connection() as conn:
            row = conn.execute(
                """
                SELECT
                  f.favorite_id, f.item_type, f.item_id, f.canonical_url, f.state, f.rev,
                  f.saved_at, f.saved_at_kind, f.updated_at, f.trashed_at, f.backfilled_at,
                  s.snapshot_id, s.snapshot_seq, s.capture_source, s.completeness, s.orig_status,
                  s.media_saved_count, s.media_total_count, s.publication_id, s.blogger_revision,
                  s.captured_at, s.title, s.source_id, s.source_name, s.platform,
                  s.author_name, s.author_handle, s.published_at, s.time_kind, s.payload_json
                FROM favorites f
                JOIN snapshots s ON s.favorite_id = f.favorite_id AND s.is_current = 1
                WHERE f.favorite_id = ?
                """,
                (favorite_id,),
            ).fetchone()
            if row is None:
                return (404, {'error': 'NOT_FOUND', 'message': 'favorite not found'})

            snap_count_row = conn.execute(
                'SELECT COUNT(*) AS cnt FROM snapshots WHERE favorite_id = ?',
                (favorite_id,),
            ).fetchone()
            media_rows = conn.execute(
                """
                SELECT sm.ord, sm.role, sm.block_index, sm.blob_sha256, sm.caption,
                       sm.orig_safe_url, sm.status, mb.mime, mb.byte_size, mb.width, mb.height
                FROM snapshot_media sm
                LEFT JOIN media_blobs mb ON mb.sha256 = sm.blob_sha256
                WHERE sm.snapshot_id = ?
                ORDER BY sm.ord ASC
                """,
                (str(row['snapshot_id']),),
            ).fetchall()

        media = []
        for mr in media_rows:
            sha = mr['blob_sha256']
            media.append({
                'ord': int(mr['ord']),
                'role': str(mr['role']),
                'block_index': mr['block_index'],
                'blob_sha256': sha,
                'media_url': f'{API_PREFIX}/media/{sha}' if sha else None,
                'mime': mr['mime'],
                'byte_size': mr['byte_size'],
                'width': mr['width'],
                'height': mr['height'],
                'caption': str(mr['caption'] or ''),
                'orig_safe_url': str(mr['orig_safe_url'] or ''),
                'status': str(mr['status']),
            })

        return (200, {
            'favorite_id': str(row['favorite_id']),
            'item_type': str(row['item_type']),
            'item_id': str(row['item_id']),
            'canonical_url': str(row['canonical_url'] or ''),
            'state': str(row['state']),
            'rev': int(row['rev']),
            'saved_at': row['saved_at'],
            'saved_at_kind': str(row['saved_at_kind']),
            'updated_at': str(row['updated_at']),
            'trashed_at': row['trashed_at'],
            'backfilled_at': row['backfilled_at'],
            'snapshot_id': str(row['snapshot_id']),
            'snapshot_seq': int(row['snapshot_seq']),
            'snapshot_count': int(snap_count_row['cnt']) if snap_count_row else 1,
            'capture_source': str(row['capture_source']),
            'completeness': str(row['completeness']),
            'orig_status': str(row['orig_status']),
            'media_saved_count': int(row['media_saved_count']),
            'media_total_count': int(row['media_total_count']),
            'publication_id': row['publication_id'],
            'blogger_revision': row['blogger_revision'],
            'captured_at': str(row['captured_at']),
            'title': str(row['title'] or ''),
            'source_id': str(row['source_id'] or ''),
            'source_name': str(row['source_name'] or ''),
            'platform': str(row['platform'] or ''),
            'author_name': str(row['author_name'] or ''),
            'author_handle': str(row['author_handle'] or ''),
            'published_at': str(row['published_at'] or ''),
            'time_kind': str(row['time_kind'] or ''),
            'payload': json.loads(str(row['payload_json'])),
            'media': media,
        })

    def get_media_blob(self, sha256: str) -> tuple[str, bytes] | None:
        """Return (mime, bytes) only when sha256 is valid and referenced by at least one snapshot."""
        if not _SHA256_RE.fullmatch(sha256):
            return None
        with self.db.read_connection() as conn:
            row = conn.execute(
                """
                SELECT mb.mime, mb.data
                FROM media_blobs mb
                WHERE mb.sha256 = ?
                  AND EXISTS (SELECT 1 FROM snapshot_media sm WHERE sm.blob_sha256 = mb.sha256)
                """,
                (sha256,),
            ).fetchone()
        if row is None:
            return None
        return (str(row['mime']), bytes(row['data']))

    # ---------- Import (K5 / S5) ----------

    def import_commit(self, parsed_payload: object) -> tuple[int, dict[str, Any]]:
        op_id: str | None = None
        if isinstance(parsed_payload, list):
            raw_items = parsed_payload
        elif isinstance(parsed_payload, dict):
            if 'op_id' in parsed_payload and parsed_payload['op_id'] is not None:
                op_id = _validate_op_id(parsed_payload['op_id'])
                if op_id is None:
                    return (400, {'error': 'INVALID_OP_ID', 'message': 'invalid op_id'})
            items_val = parsed_payload.get('items')
            if not isinstance(items_val, list):
                return (400, {'error': 'INVALID_PAYLOAD', 'message': 'items must be a list'})
            raw_items = items_val
        else:
            return (400, {'error': 'INVALID_PAYLOAD', 'message': 'payload must be an object or array'})

        if len(raw_items) > MAX_IMPORT_ITEMS:
            return (400, {
                'error': 'IMPORT_LIMIT_EXCEEDED',
                'message': f'at most {MAX_IMPORT_ITEMS} items allowed per import',
                'max_items': MAX_IMPORT_ITEMS,
            })

        if op_id is not None:
            with self.db.read_connection() as conn:
                replay = self._check_op_id(conn, op_id, 'import_batch')
                if replay is not None:
                    return replay

        total_received = len(raw_items)
        invalid_count = 0
        duplicate_in_batch = 0
        seen_keys: set[tuple[str, str, str]] = set()
        normalized_entries: list[dict[str, Any]] = []

        for entry in raw_items:
            if isinstance(entry, str):
                ident = entry.strip()
                if not ident or len(ident) > 256:
                    invalid_count += 1
                    continue
                is_hot = ident.startswith(('hot-', 'hot:'))
                if is_hot:
                    # Pure-ID hot item without canonical_url cannot satisfy hot uniqueness constraint
                    invalid_count += 1
                    continue
                dedup_key = ('non_hot', ident, '')
                if dedup_key in seen_keys:
                    duplicate_in_batch += 1
                    continue
                seen_keys.add(dedup_key)
                normalized_entries.append({
                    'is_hot': False,
                    'item_id': ident,
                    'canonical_url': '',
                    'has_card': False,
                    'card': {},
                    'saved_at': None,
                })
                continue

            if not isinstance(entry, dict):
                invalid_count += 1
                continue
            ident_raw = entry.get('id')
            if not isinstance(ident_raw, str) or not ident_raw.strip() or len(ident_raw.strip()) > 256:
                invalid_count += 1
                continue
            ident = ident_raw.strip()
            is_hot = _is_legacy_hot_entry(entry)
            c_url = sanitize_http_url(entry.get('url'))
            if is_hot and not c_url:
                invalid_count += 1
                continue

            dedup_key = ('hot', ident, c_url) if is_hot else ('non_hot', ident, '')
            if dedup_key in seen_keys:
                duplicate_in_batch += 1
                continue
            seen_keys.add(dedup_key)

            has_card = bool(
                _clean_text(entry.get('title'), max_len=1024)
                or _clean_text(entry.get('summary'), max_len=4096)
                or c_url
            )
            normalized_entries.append({
                'is_hot': is_hot,
                'item_id': ident,
                'canonical_url': c_url,
                'has_card': has_card,
                'card': entry,
                'saved_at': _normalize_iso_or_none(entry.get('saved_at')),
            })

        # Pre-check existing items & resolve new ones from site trees outside SQLite write lock
        now_iso = self._now_iso()
        with self.db.read_connection() as conn:
            existing_non_hot = {
                str(r['item_id']): str(r['state'])
                for r in conn.execute("SELECT item_id, state FROM favorites WHERE item_type != 'hot'").fetchall()
            }
            existing_hot = {
                (str(r['item_id']), str(r['canonical_url'])): str(r['state'])
                for r in conn.execute("SELECT item_id, canonical_url, state FROM favorites WHERE item_type = 'hot'").fetchall()
            }

        resolved_captures: dict[tuple[str, str, str], CapturedSnapshot | None] = {}
        for rec in normalized_entries:
            if rec['is_hot']:
                key = ('hot', rec['item_id'], rec['canonical_url'])
                if (rec['item_id'], rec['canonical_url']) in existing_hot:
                    continue
                resolved_captures[key] = self.site_reader.read_hot_item(
                    rec['item_id'], rec['canonical_url'], now_iso=now_iso
                )
            else:
                key = ('non_hot', rec['item_id'], '')
                if rec['item_id'] in existing_non_hot:
                    continue
                resolved_captures[key] = self.site_reader.read_item(rec['item_id'], now_iso=now_iso)

        skipped_existing_active = 0
        skipped_existing_trashed = 0
        imported_backfilled = 0
        imported_legacy_card = 0
        imported_pending_reconcile = 0

        try:
            with self.db.write_transaction(check_disk_guard=True) as conn:
                if op_id is not None:
                    replay = self._check_op_id(conn, op_id, 'import_batch')
                    if replay is not None:
                        return replay

                for rec in normalized_entries:
                    is_hot = rec['is_hot']
                    item_id = rec['item_id']
                    c_url = rec['canonical_url']
                    existing = self._lookup_favorite_row(conn, 'hot' if is_hot else 'news', item_id, c_url)
                    if existing is not None:
                        if str(existing['state']) == 'trashed':
                            skipped_existing_trashed += 1
                        else:
                            skipped_existing_active += 1
                        continue

                    key = ('hot', item_id, c_url) if is_hot else ('non_hot', item_id, '')
                    captured = resolved_captures.get(key)
                    fav_id = 'fav_' + secrets.token_hex(12)
                    saved_at = rec['saved_at']

                    if captured is not None:
                        final_url = captured.canonical_url or c_url
                        conn.execute(
                            """
                            INSERT INTO favorites (
                              favorite_id, item_type, item_id, canonical_url, state, rev,
                              saved_at, saved_at_kind, updated_at, trashed_at, backfilled_at
                            ) VALUES (?, ?, ?, ?, 'active', 1, ?, 'imported', ?, NULL, ?)
                            """,
                            (fav_id, captured.item_type, item_id, final_url, saved_at, now_iso, now_iso),
                        )
                        self._insert_captured_snapshot(
                            conn,
                            favorite_id=fav_id,
                            snapshot_seq=1,
                            captured=captured,
                            capture_source_override='import_backfill',
                            now_iso=now_iso,
                        )
                        imported_backfilled += 1
                    elif rec['has_card']:
                        target_type = 'hot' if is_hot else 'legacy'
                        payload, meta_fields, resolved_url = _sanitize_fallback_card(
                            target_type, item_id, c_url, rec['card']
                        )
                        completeness = 'link_only' if is_hot else 'legacy_card'
                        conn.execute(
                            """
                            INSERT INTO favorites (
                              favorite_id, item_type, item_id, canonical_url, state, rev,
                              saved_at, saved_at_kind, updated_at, trashed_at, backfilled_at
                            ) VALUES (?, ?, ?, ?, 'active', 1, ?, 'imported', ?, NULL, NULL)
                            """,
                            (fav_id, target_type, item_id, resolved_url, saved_at, now_iso),
                        )
                        snap_id = 'snap_' + secrets.token_hex(12)
                        conn.execute(
                            """
                            INSERT INTO snapshots (
                              snapshot_id, favorite_id, snapshot_seq, is_current, capture_source,
                              completeness, orig_status, media_saved_count, media_total_count,
                              publication_id, blogger_revision, captured_at,
                              title, source_id, source_name, platform, author_name, author_handle,
                              published_at, time_kind, payload_json
                            ) VALUES (?, ?, 1, 1, 'client_card_unverified', ?, 'not_applicable', 0, 0, NULL, NULL, ?,
                                      ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                snap_id,
                                fav_id,
                                completeness,
                                now_iso,
                                meta_fields['title'],
                                meta_fields['source_id'],
                                meta_fields['source_name'],
                                meta_fields['platform'],
                                meta_fields['author_name'],
                                meta_fields['author_handle'],
                                meta_fields['published_at'],
                                meta_fields['time_kind'],
                                json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                            ),
                        )
                        imported_legacy_card += 1
                    else:
                        payload = {
                            'schema': 'rebang.fav-snapshot/1',
                            'item_type': 'legacy',
                            'item_id': item_id,
                            'canonical_url': '',
                            'title': '',
                            'summary': '',
                            'body': '',
                            'blocks': [],
                        }
                        conn.execute(
                            """
                            INSERT INTO favorites (
                              favorite_id, item_type, item_id, canonical_url, state, rev,
                              saved_at, saved_at_kind, updated_at, trashed_at, backfilled_at
                            ) VALUES (?, 'legacy', ?, '', 'active', 1, ?, 'imported', ?, NULL, NULL)
                            """,
                            (fav_id, item_id, saved_at, now_iso),
                        )
                        snap_id = 'snap_' + secrets.token_hex(12)
                        conn.execute(
                            """
                            INSERT INTO snapshots (
                              snapshot_id, favorite_id, snapshot_seq, is_current, capture_source,
                              completeness, orig_status, media_saved_count, media_total_count,
                              publication_id, blogger_revision, captured_at,
                              title, source_id, source_name, platform, author_name, author_handle,
                              published_at, time_kind, payload_json
                            ) VALUES (?, ?, 1, 1, 'client_card_unverified', 'pending_reconcile', 'not_applicable', 0, 0,
                                      NULL, NULL, ?, '', '', '', '', '', '', '', '', ?)
                            """,
                            (
                                snap_id,
                                fav_id,
                                now_iso,
                                json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                            ),
                        )
                        imported_pending_reconcile += 1

                imported_total = imported_backfilled + imported_legacy_card + imported_pending_reconcile
                if imported_total > 0:
                    server_rev = self.db.bump_server_rev(conn)
                else:
                    server_rev = self.db.get_server_rev(conn)

                accounted = (
                    invalid_count
                    + duplicate_in_batch
                    + skipped_existing_active
                    + skipped_existing_trashed
                    + imported_total
                )
                result: dict[str, Any] = {
                    'total_received': total_received,
                    'invalid_count': invalid_count,
                    'duplicate_in_batch': duplicate_in_batch,
                    'skipped_existing_active': skipped_existing_active,
                    'skipped_existing_trashed': skipped_existing_trashed,
                    'imported_backfilled': imported_backfilled,
                    'imported_legacy_card': imported_legacy_card,
                    'imported_pending_reconcile': imported_pending_reconcile,
                    'imported_total': imported_total,
                    'identity_ok': accounted == total_received,
                    'server_rev': server_rev,
                }
                if op_id is not None:
                    self._record_op(conn, op_id, 'import_batch', None, 200, result, now_iso)
                return (200, result)
        except DiskGuardError as exc:
            return (507, {'error': 'DISK_GUARD_ACTIVE', 'reason': exc.reason, 'disk_guard': exc.details})

    # ---------- Export Ticket ----------

    def export_issue_ticket(
        self, session: SessionInfo, body: dict[str, Any], *, client_ip: str
    ) -> tuple[int, dict[str, Any]]:
        if self.auth.check_rate_limit(client_ip):
            return (429, {'error': 'RATE_LIMITED', 'message': 'too many failed attempts'})
        password = body.get('password')
        if not isinstance(password, str) or not self.auth.verify_owner_password(password):
            self.auth.record_auth_failure(client_ip)
            return (401, {'error': 'AUTH_FAILED', 'message': 'authentication failed'})
        ticket = self.auth.issue_export_ticket(session)
        return (200, {
            'ticket': ticket.ticket,
            'download_url': f'{API_PREFIX}/export/download/{ticket.ticket}',
            'expires_in': self.config.export_ticket_ttl_seconds,
        })
