#!/usr/bin/env python3
"""Empty-environment bare-metal restore verification drill for Shiguang favorites vault (item:925 M14).

Strictly Python 3.10+ standard library (+ in-repo rebang.fav_server).
NEVER mutates the source database, encrypted backup, sha256 sidecar, or identity key file.

Pipeline (executed in a fresh isolated empty temporary directory):
  1. Verify ciphertext .sha256 sidecar against .sqlite3.age (fail immediately on any 1-byte tamper).
  2. Decrypt via `age -d -i <identity_file> -o <restored.sqlite3> <.sqlite3.age>`.
  3. Run PRAGMA integrity_check & PRAGMA foreign_key_check; verify counts of favorites/snapshots/media_blobs,
     recompute SHA-256 for every media_blobs row, and record trashed favorite IDs.
  4. Execute disaster-recovery auth reset: DELETE all rows from `sessions` (invalidating all pre-disaster
     sessions) and reset a fresh temporary `owner.json` password via `rebang.fav_server.cli passwd`.
  5. Start a temporary isolated FavApplication over Unix Domain Socket (or loopback TCP) with an empty
     site_root and verify:
       - Anonymous access to private endpoints returns 401
       - Pre-disaster session tokens are rejected with 401
       - Login with reset password succeeds
       - /state preserves active & trashed sets without resurrecting trashed items
       - Bilingual long articles (including orig) and all saved media blobs are readable over HTTP
       - One-time export ticket streams a valid ZIP (manifest.json, favorites.json, markdown/*.md, media/*)
         and rejects ticket replay (403)
  6. Emit a structured verification report comparing elapsed time against RTO <= 4h (14400s).
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rebang.fav_server import (
    API_PREFIX,
    FavApplication,
    FavConfig,
    cli,
    make_tcp_server,
    make_unix_server,
)
from rebang.fav_server.export_zip import _escape_md_text
from rebang.fav_server.media import extension_for_mime

DEFAULT_RTO_SECONDS = 4 * 3600  # 4 hours
DEFAULT_AGE_TIMEOUT_SECONDS = 180
DEFAULT_ORIGIN = 'https://news.kwinweng.com'
SHA256_LINE_RE = re.compile(r'^([0-9a-f]{64})[ \t]+\*?(.+)$')


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_sha256_sidecar(sha_path: Path, expected_basename: str) -> str | None:
    if not sha_path.is_file() or sha_path.is_symlink():
        return None
    try:
        lines = [line.strip() for line in sha_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    except (OSError, UnicodeDecodeError):
        return None
    if len(lines) != 1:
        return None
    m = SHA256_LINE_RE.fullmatch(lines[0])
    if not m:
        return None
    digest, name = m.group(1), m.group(2).strip()
    if name != expected_basename or Path(name).name != expected_basename:
        return None
    return digest


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 15.0) -> None:
        super().__init__('localhost', timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _http_request(
    *,
    unix_socket: Path | None,
    tcp_port: int | None,
    method: str,
    path: str,
    body_obj: dict[str, Any] | None = None,
    cookie: str | None = None,
    origin: str | None = DEFAULT_ORIGIN,
) -> tuple[int, dict[str, str], bytes]:
    if unix_socket is not None:
        conn: http.client.HTTPConnection = _UnixHTTPConnection(str(unix_socket), timeout=15.0)
    else:
        assert tcp_port is not None
        conn = http.client.HTTPConnection('127.0.0.1', tcp_port, timeout=15.0)
    try:
        headers: dict[str, str] = {
            'Host': 'news.kwinweng.com',
            'X-Real-IP': '127.0.0.1',
        }
        if cookie:
            headers['Cookie'] = cookie
        raw_body: bytes | None = None
        if body_obj is not None:
            raw_body = json.dumps(body_obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            headers['Content-Type'] = 'application/json'
            headers['Content-Length'] = str(len(raw_body))
            if origin:
                headers['Origin'] = origin
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        data = resp.read()
        return resp.status, resp_headers, data
    finally:
        conn.close()


def _extract_cookie_pair(set_cookie_header: str, cookie_name: str) -> str | None:
    if not set_cookie_header:
        return None
    first = set_cookie_header.split(';', 1)[0].strip()
    if first.startswith(cookie_name + '='):
        return first
    return None


def _extract_expected_md_snippets(payload: dict[str, Any], *, orig_status: str) -> tuple[list[str], list[str]]:
    """Extract escaped Markdown body/summary and original-text snippets expected in exported Markdown (B5)."""
    body_needles: list[str] = []

    def _add_block_line(raw: object, *, single_line: bool = False) -> None:
        if not isinstance(raw, str):
            return
        for line in raw.replace('\r\n', '\n').replace('\r', '\n').splitlines():
            trimmed = line.strip()
            if trimmed:
                needle = _escape_md_text(trimmed, single_line=single_line)
                if needle:
                    body_needles.append(needle)
                return

    blocks = payload.get('blocks')
    if isinstance(blocks, list) and blocks:
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            btype = blk.get('type')
            if btype in ('p', 'quote'):
                _add_block_line(blk.get('text'), single_line=False)
            elif btype == 'h':
                _add_block_line(blk.get('text'), single_line=True)
            elif btype == 'pre':
                text = str(blk.get('text') or '').strip()
                if text:
                    first_line = text.splitlines()[0].strip()
                    if first_line:
                        body_needles.append(first_line)
            elif btype in ('ul', 'ol'):
                for entry in blk.get('items') or ():
                    _add_block_line(entry, single_line=True)
                    if body_needles:
                        break
            if body_needles:
                break
    else:
        _add_block_line(payload.get('body'), single_line=False)

    if not body_needles:
        _add_block_line(payload.get('summary'), single_line=False)

    orig_needles: list[str] = []
    if orig_status == 'saved':
        orig = payload.get('orig')
        if isinstance(orig, dict):
            for key, single in (('title', True), ('summary', False), ('body', False)):
                val = orig.get(key)
                if isinstance(val, str) and val.strip():
                    first_line = next((ln.strip() for ln in val.splitlines() if ln.strip()), '')
                    if first_line:
                        orig_needles.append(_escape_md_text(first_line, single_line=single))
                        break
            if not orig_needles:
                for para in orig.get('texts') or ():
                    if isinstance(para, str) and para.strip():
                        first_line = next((ln.strip() for ln in para.splitlines() if ln.strip()), '')
                        if first_line:
                            orig_needles.append(_escape_md_text(first_line, single_line=False))
                            break
    return body_needles, orig_needles


def verify_export_zip_file(
    zip_path: Path,
    *,
    expected_favorites: dict[str, dict[str, Any]],
    expected_blob_paths: dict[str, str],
    expected_active_ids: set[str],
    expected_trashed_ids: set[str],
) -> tuple[dict[str, Any], list[str]]:
    """Strictly verify streamed export ZIP manifest, favorites, Markdown content, and media BLOBs (B5)."""
    zip_errors: list[str] = []
    md_checked = 0
    zip_media_checked = 0
    exported_media_shas: set[str] = set()

    with zipfile.ZipFile(zip_path, 'r') as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            zip_errors.append(f'export ZIP CRC error in member: {bad_member}')

        names = set(zf.namelist())
        total_expected = len(expected_active_ids) + len(expected_trashed_ids)

        if 'manifest.json' not in names or 'favorites.json' not in names:
            zip_errors.append('export ZIP missing manifest.json or favorites.json')
        else:
            manifest_doc = json.loads(zf.read('manifest.json').decode('utf-8'))
            favs_doc = json.loads(zf.read('favorites.json').decode('utf-8'))
            exp_counts = manifest_doc.get('counts', {})
            if (
                exp_counts.get('total_favorites') != total_expected
                or exp_counts.get('active') != len(expected_active_ids)
                or exp_counts.get('trashed') != len(expected_trashed_ids)
                or exp_counts.get('media_blobs') != len(expected_blob_paths)
            ):
                zip_errors.append(
                    f'export manifest.json counts mismatch: got={exp_counts!r} '
                    f'expected=(total={total_expected}, active={len(expected_active_ids)}, '
                    f'trashed={len(expected_trashed_ids)}, media_blobs={len(expected_blob_paths)})'
                )
            exported_items = favs_doc.get('items', [])
            exported_ids = {str(it.get('favorite_id')) for it in exported_items if isinstance(it, dict)}
            if exported_ids != (expected_active_ids | expected_trashed_ids):
                zip_errors.append('export favorites.json favorite_id set mismatch')
            for it in exported_items:
                if not isinstance(it, dict):
                    continue
                fid = str(it.get('favorite_id') or '')
                meta = expected_favorites.get(fid)
                if meta is not None and str(it.get('state')) != str(meta['state']):
                    zip_errors.append(f'export favorites.json state mismatch for {fid}')

        # Verify every favorite Markdown file has title, body/summary content, and orig section when saved
        for fav_id in sorted(expected_active_ids | expected_trashed_ids):
            md_name = f'markdown/{fav_id}.md'
            if md_name not in names:
                zip_errors.append(f'export ZIP missing {md_name}')
                continue
            md_text = zf.read(md_name).decode('utf-8')
            first_line = md_text.splitlines()[0] if md_text.splitlines() else ''
            if not first_line.startswith('# '):
                zip_errors.append(f'export Markdown malformed heading: {md_name}')
                continue

            meta = expected_favorites.get(fav_id, {})
            exp_title = str(meta.get('title') or '').strip()
            if exp_title:
                escaped_title = _escape_md_text(exp_title, single_line=True)
                if escaped_title not in first_line:
                    zip_errors.append(f'export Markdown title mismatch: {md_name}')
                    continue

            body_needles = meta.get('body_needles') or []
            missing_body = [n for n in body_needles if n not in md_text]
            if missing_body:
                zip_errors.append(f'export Markdown missing body content: {md_name}')
                continue

            orig_status = str(meta.get('orig_status') or '')
            orig_needles = meta.get('orig_needles') or []
            if orig_status == 'saved':
                if '## 原文' not in md_text:
                    zip_errors.append(f'export Markdown missing orig heading: {md_name}')
                    continue
                missing_orig = [n for n in orig_needles if n not in md_text]
                if missing_orig:
                    zip_errors.append(f'export Markdown missing orig content: {md_name}')
                    continue

            md_checked += 1

        # Verify every expected media BLOB exists in ZIP and matches exact byte SHA-256
        for sha, expected_member in sorted(expected_blob_paths.items()):
            if expected_member not in names:
                zip_errors.append(f'export ZIP missing expected media: {expected_member}')
                continue
            data_bytes = zf.read(expected_member)
            if hashlib.sha256(data_bytes).hexdigest() != sha:
                zip_errors.append(f'export ZIP media digest mismatch: {expected_member}')
                continue
            exported_media_shas.add(sha)
            zip_media_checked += 1

        # Also verify no unexpected/corrupted extra media files were written
        for member in sorted(names):
            if not member.startswith('media/'):
                continue
            stem = Path(member).stem
            if stem not in expected_blob_paths:
                zip_errors.append(f'export ZIP contains unexpected media member: {member}')

    if exported_media_shas != set(expected_blob_paths.keys()):
        zip_errors.append(
            f'export ZIP media set incomplete: verified={len(exported_media_shas)} '
            f'expected={len(expected_blob_paths)}'
        )

    summary = {
        'export_zip_ok': len(zip_errors) == 0,
        'export_markdown_verified': md_checked,
        'export_media_verified': zip_media_checked,
        'export_media_expected': len(expected_blob_paths),
    }
    return summary, zip_errors


def _run_cli_passwd(auth_path: Path, db_path: Path, password: str, *, iterations: int) -> None:
    """Invoke the real rebang.fav_server.cli passwd command via stdin without printing secrets."""
    fake_stdin = io.StringIO(password + '\n')
    fake_stdout = io.StringIO()
    fake_stderr = io.StringIO()
    orig_stdin = sys.stdin
    try:
        sys.stdin = fake_stdin
        with contextlib.redirect_stdout(fake_stdout), contextlib.redirect_stderr(fake_stderr):
            rc = cli.main([
                'passwd',
                '--auth-path', str(auth_path),
                '--db-path', str(db_path),
                '--password-stdin',
                '--iterations', str(iterations),
            ])
    finally:
        sys.stdin = orig_stdin
    if rc != 0:
        raise RuntimeError(f'cli passwd failed (rc={rc}): {fake_stderr.getvalue().strip()}')


def verify_fav_restore(
    *,
    backup_age: Path,
    identity_file: Path,
    sha256_file: Path | None = None,
    age_bin: str = 'age',
    age_timeout: int = DEFAULT_AGE_TIMEOUT_SECONDS,
    transport: str = 'unix',
    rto_seconds: int = DEFAULT_RTO_SECONDS,
    pbkdf2_iterations: int = 10_000,
    old_session_tokens: list[str] | None = None,
    keep_temp: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Run full empty-environment restore drill and return ``(exit_code, report_dict)``."""
    t0 = time.monotonic()
    started_at = _utc_iso(time.time())
    backup_age = Path(backup_age)
    identity_file = Path(identity_file)
    sha_path = Path(sha256_file) if sha256_file is not None else Path(str(backup_age) + '.sha256')

    errors: list[str] = []
    report: dict[str, Any] = {
        'schema': 'rebang.fav-restore-verify/1',
        'started_at': started_at,
        'finished_at': None,
        'backup_file': backup_age.name,
        'ok': False,
        'elapsed_seconds': 0.0,
        'rto_limit_seconds': int(rto_seconds),
        'within_rto': False,
        'sha256_ok': False,
        'ciphertext_sha256': None,
        'decrypt_ok': False,
        'integrity_ok': False,
        'foreign_keys_ok': False,
        'server_rev': None,
        'counts': {},
        'media_blobs_verified': 0,
        'media_blobs_failed': 0,
        'trashed_preserved': False,
        'old_sessions_wiped': 0,
        'sessions_after_wipe': None,
        'http_checks': {},
        'errors': errors,
    }

    def _finalize() -> tuple[int, dict[str, Any]]:
        elapsed = round(time.monotonic() - t0, 3)
        report['elapsed_seconds'] = elapsed
        report['finished_at'] = _utc_iso(time.time())
        report['within_rto'] = elapsed <= rto_seconds
        report['ok'] = len(errors) == 0 and bool(report['within_rto'])
        return (0 if report['ok'] else 1), report

    # Step 1: Validate inputs & ciphertext SHA-256
    if not backup_age.is_file() or backup_age.is_symlink():
        errors.append(f'backup_age missing or symlink: {backup_age}')
        return _finalize()
    if not identity_file.is_file() or identity_file.is_symlink():
        errors.append(f'identity_file missing or symlink: {identity_file}')
        return _finalize()

    expected_sha = _parse_sha256_sidecar(sha_path, backup_age.name)
    if expected_sha is None:
        errors.append(f'sha256 sidecar missing or invalid: {sha_path}')
        return _finalize()

    actual_sha = _sha256_file(backup_age)
    report['ciphertext_sha256'] = actual_sha
    if actual_sha != expected_sha:
        errors.append('ciphertext_sha256_mismatch')
        return _finalize()
    report['sha256_ok'] = True

    # Step 2: Create brand-new empty temporary environment & decrypt with age -d
    work_dir = Path(tempfile.mkdtemp(prefix='sgfav-rst-'))
    short_sock_dir: Path | None = None
    server = None
    server_thread: threading.Thread | None = None
    try:
        db_dir = work_dir / 'db'
        auth_dir = work_dir / 'auth'
        empty_site_dir = work_dir / 'empty-site'
        db_dir.mkdir(mode=0o700)
        auth_dir.mkdir(mode=0o700)
        empty_site_dir.mkdir(mode=0o755)
        os.chmod(db_dir, 0o700)
        os.chmod(auth_dir, 0o700)

        restored_db = db_dir / 'favorites.sqlite3'
        auth_path = auth_dir / 'owner.json'

        try:
            proc = subprocess.run(
                [age_bin, '-d', '-i', str(identity_file), '-o', str(restored_db), str(backup_age)],
                capture_output=True,
                text=True,
                timeout=age_timeout,
                check=False,
            )
        except FileNotFoundError:
            errors.append(f'age binary not found: {age_bin}')
            return _finalize()
        except subprocess.TimeoutExpired:
            errors.append(f'age decryption timed out after {age_timeout}s')
            return _finalize()

        if proc.returncode != 0 or not restored_db.is_file() or restored_db.stat().st_size == 0:
            err_msg = (proc.stderr or proc.stdout or '').strip()[:300]
            errors.append(f'age decryption failed (rc={proc.returncode}): {err_msg}')
            return _finalize()
        os.chmod(restored_db, 0o600)
        report['decrypt_ok'] = True

        # Step 3: SQLite integrity, foreign keys, counts, media SHA-256, and trashed snapshot
        conn = sqlite3.connect(str(restored_db), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA journal_mode=DELETE;')
            conn.execute('PRAGMA synchronous=FULL;')
            conn.execute('PRAGMA foreign_keys=ON;')
            conn.execute('PRAGMA busy_timeout=5000;')

            integrity = [str(r[0]) for r in conn.execute('PRAGMA integrity_check;').fetchall()]
            report['integrity_ok'] = integrity == ['ok']
            if not report['integrity_ok']:
                errors.append(f'sqlite integrity_check failed: {integrity!r}')

            fk_rows = conn.execute('PRAGMA foreign_key_check;').fetchall()
            report['foreign_keys_ok'] = len(fk_rows) == 0
            if not report['foreign_keys_ok']:
                errors.append(f'sqlite foreign_key_check failed: {len(fk_rows)} violation(s)')

            rev_row = conn.execute("SELECT value FROM schema_meta WHERE key = 'server_rev'").fetchone()
            report['server_rev'] = int(rev_row['value']) if rev_row else 0

            fav_rows = conn.execute('SELECT favorite_id, state FROM favorites').fetchall()
            pre_active_ids = {str(r['favorite_id']) for r in fav_rows if str(r['state']) == 'active'}
            pre_trashed_ids = {str(r['favorite_id']) for r in fav_rows if str(r['state']) == 'trashed'}
            snap_count = int(conn.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0])
            blob_count = int(conn.execute('SELECT COUNT(*) FROM media_blobs').fetchone()[0])
            snap_media_count = int(conn.execute('SELECT COUNT(*) FROM snapshot_media').fetchone()[0])
            pre_sessions_count = int(conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0])

            report['counts'] = {
                'favorites_total': len(fav_rows),
                'favorites_active': len(pre_active_ids),
                'favorites_trashed': len(pre_trashed_ids),
                'snapshots': snap_count,
                'media_blobs': blob_count,
                'snapshot_media': snap_media_count,
                'sessions_pre_wipe': pre_sessions_count,
            }

            # Verify every media blob content SHA-256 and byte_size
            blobs_verified = 0
            blobs_failed = 0
            for row in conn.execute('SELECT sha256, byte_size, data FROM media_blobs').fetchall():
                expected_blob_sha = str(row['sha256'])
                raw_data = bytes(row['data'])
                actual_blob_sha = hashlib.sha256(raw_data).hexdigest()
                if actual_blob_sha == expected_blob_sha and len(raw_data) == int(row['byte_size']):
                    blobs_verified += 1
                else:
                    blobs_failed += 1
                    errors.append(f'media_blob sha256/size mismatch: {expected_blob_sha}')
            report['media_blobs_verified'] = blobs_verified
            report['media_blobs_failed'] = blobs_failed

            # Collect media blobs referenced by current snapshots for live HTTP & ZIP verification
            active_blob_rows = conn.execute(
                """
                SELECT DISTINCT sm.blob_sha256, mb.mime
                FROM snapshots s
                JOIN snapshot_media sm ON sm.snapshot_id = s.snapshot_id
                JOIN media_blobs mb ON mb.sha256 = sm.blob_sha256
                WHERE s.is_current = 1 AND sm.blob_sha256 IS NOT NULL
                ORDER BY sm.blob_sha256 ASC
                """
            ).fetchall()
            active_blob_shas = [str(r['blob_sha256']) for r in active_blob_rows]
            expected_blob_paths = {
                str(r['blob_sha256']): f"media/{r['blob_sha256']}.{extension_for_mime(str(r['mime']))}"
                for r in active_blob_rows
            }

            expected_favorites: dict[str, dict[str, Any]] = {}
            orig_saved_fav_ids: set[str] = set()
            snap_detail_rows = conn.execute(
                """
                SELECT f.favorite_id, f.item_id, f.state, s.title, s.orig_status, s.payload_json
                FROM favorites f
                JOIN snapshots s ON s.favorite_id = f.favorite_id AND s.is_current = 1
                """
            ).fetchall()
            for sr in snap_detail_rows:
                fid = str(sr['favorite_id'])
                orig_status = str(sr['orig_status'] or '')
                try:
                    payload_obj = json.loads(str(sr['payload_json']))
                except json.JSONDecodeError:
                    payload_obj = {}
                if not isinstance(payload_obj, dict):
                    payload_obj = {}
                title_str = str(sr['title'] or payload_obj.get('title') or sr['item_id'] or '').strip()
                body_needles, orig_needles = _extract_expected_md_snippets(
                    payload_obj, orig_status=orig_status
                )
                expected_favorites[fid] = {
                    'state': str(sr['state']),
                    'title': title_str,
                    'orig_status': orig_status,
                    'body_needles': body_needles,
                    'orig_needles': orig_needles,
                }
                if str(sr['state']) == 'active' and orig_status == 'saved':
                    orig_saved_fav_ids.add(fid)

            # Step 4: Recovery step — wipe all pre-disaster sessions
            conn.execute('BEGIN IMMEDIATE')
            cur = conn.execute('DELETE FROM sessions')
            wiped = int(cur.rowcount)
            conn.execute('COMMIT')
            remaining_sessions = int(conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0])
            report['old_sessions_wiped'] = max(wiped, pre_sessions_count)
            report['sessions_after_wipe'] = remaining_sessions
            if remaining_sessions != 0:
                errors.append(f'sessions table not empty after wipe: {remaining_sessions}')
        finally:
            conn.close()

        if errors:
            return _finalize()

        # Reset temporary owner.json via official rebang.fav_server.cli passwd
        ephemeral_password = 'rst-' + secrets.token_urlsafe(24)
        _run_cli_passwd(auth_path, restored_db, ephemeral_password, iterations=pbkdf2_iterations)

        # Step 5: Boot isolated temporary FavApplication over Unix Socket (or loopback TCP)
        cfg = FavConfig(
            db_path=restored_db,
            auth_path=auth_path,
            site_root=empty_site_dir,
            site_prev_root=None,
            allowed_origins=(DEFAULT_ORIGIN,),
            static_reserve_bytes=0,  # allow drill on small tmpfs/containers
            pbkdf2_iterations=pbkdf2_iterations,
            enforce_permissions=True,
        )
        log_buf = io.StringIO()
        app = FavApplication(cfg, log_stream=log_buf)
        app.startup_check()

        unix_sock: Path | None = None
        tcp_port: int | None = None
        if transport == 'unix':
            candidate_sock = work_dir / 'a.sock'
            if len(str(candidate_sock).encode('utf-8')) >= 96:
                short_sock_dir = Path(tempfile.mkdtemp(prefix='sgf-', dir='/tmp'))
                os.chmod(short_sock_dir, 0o700)
                candidate_sock = short_sock_dir / 'a.sock'
            server = make_unix_server(app, candidate_sock)
            unix_sock = candidate_sock
        elif transport == 'tcp':
            server = make_tcp_server(app, host='127.0.0.1', port=0)
            tcp_port = int(server.server_address[1])
        else:
            errors.append(f'unsupported transport: {transport}')
            return _finalize()

        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        http_checks: dict[str, Any] = {'transport': transport}
        report['http_checks'] = http_checks

        # 5a. Anonymous access must be rejected
        st_status, _, body_status = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='GET', path=f'{API_PREFIX}/auth/status'
        )
        st_anon_state, _, _ = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='GET', path=f'{API_PREFIX}/state'
        )
        st_anon_items, _, _ = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='GET', path=f'{API_PREFIX}/items'
        )
        anon_ok = (
            st_status == 200
            and json.loads(body_status.decode('utf-8')).get('authenticated') is False
            and st_anon_state == 401
            and st_anon_items == 401
        )
        if active_blob_shas:
            st_anon_media, _, _ = _http_request(
                unix_socket=unix_sock, tcp_port=tcp_port, method='GET',
                path=f'{API_PREFIX}/media/{active_blob_shas[0]}',
            )
            anon_ok = anon_ok and (st_anon_media == 401)
        http_checks['anonymous_rejected'] = anon_ok
        if not anon_ok:
            errors.append('anonymous access check failed')

        # 5b. Old pre-disaster session tokens must be rejected (401)
        tokens_to_test = list(old_session_tokens or []) + [secrets.token_hex(32)]
        old_rejected_all = True
        for old_tok in tokens_to_test:
            st_old, _, _ = _http_request(
                unix_socket=unix_sock, tcp_port=tcp_port, method='GET', path=f'{API_PREFIX}/state',
                cookie=f'{cfg.cookie_name}={old_tok}',
            )
            if st_old != 401:
                old_rejected_all = False
                errors.append(f'old session token was not rejected (HTTP {st_old})')
        http_checks['old_sessions_rejected'] = old_rejected_all

        # 5c. Login with temporary recovery password
        st_login, hdrs_login, body_login = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='POST', path=f'{API_PREFIX}/auth/login',
            body_obj={'password': ephemeral_password, 'device_label': 'restore-verify-drill'},
        )
        cookie_pair = _extract_cookie_pair(hdrs_login.get('set-cookie', ''), cfg.cookie_name)
        login_ok = (
            st_login == 200
            and json.loads(body_login.decode('utf-8')).get('authenticated') is True
            and cookie_pair is not None
        )
        http_checks['login_ok'] = login_ok
        if not login_ok or cookie_pair is None:
            errors.append(f'login with recovery password failed (HTTP {st_login})')
            return _finalize()

        # 5d. Verify /state counts & trashed items NOT resurrected
        st_state, _, body_state = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='GET', path=f'{API_PREFIX}/state',
            cookie=cookie_pair,
        )
        if st_state != 200:
            errors.append(f'GET /state failed (HTTP {st_state})')
            return _finalize()
        state_doc = json.loads(body_state.decode('utf-8'))
        live_items = state_doc.get('items', [])
        live_active_ids = {str(it['favorite_id']) for it in live_items if it.get('state') == 'active'}
        live_trashed_ids = {str(it['favorite_id']) for it in live_items if it.get('state') == 'trashed'}
        trashed_ok = (live_trashed_ids == pre_trashed_ids) and (live_active_ids == pre_active_ids)
        report['trashed_preserved'] = trashed_ok
        http_checks['state_matches_db'] = trashed_ok
        if not trashed_ok:
            errors.append('restored /state active/trashed sets do not match decrypted DB (trashed resurrection check failed)')

        # 5e. Verify reading active items & bilingual original text
        items_readable = 0
        bilingual_verified = 0
        for fav_id in sorted(pre_active_ids):
            st_item, _, body_item = _http_request(
                unix_socket=unix_sock, tcp_port=tcp_port, method='GET',
                path=f'{API_PREFIX}/items/{fav_id}', cookie=cookie_pair,
            )
            if st_item != 200:
                errors.append(f'GET /items/{fav_id} failed (HTTP {st_item})')
                continue
            item_doc = json.loads(body_item.decode('utf-8'))
            payload = item_doc.get('payload')
            if not isinstance(payload, dict):
                errors.append(f'item {fav_id} missing structured payload')
                continue
            items_readable += 1
            if fav_id in orig_saved_fav_ids:
                orig = payload.get('orig')
                if isinstance(orig, dict) and (orig.get('body') or orig.get('texts') or orig.get('title')):
                    bilingual_verified += 1
                else:
                    errors.append(f'bilingual item {fav_id} missing readable orig content')
        http_checks['items_readable'] = items_readable
        http_checks['bilingual_items_verified'] = bilingual_verified

        # 5f. Verify reading every saved media blob over HTTP
        http_media_ok = 0
        for sha in active_blob_shas:
            st_media, _, raw_media = _http_request(
                unix_socket=unix_sock, tcp_port=tcp_port, method='GET',
                path=f'{API_PREFIX}/media/{sha}', cookie=cookie_pair,
            )
            if st_media != 200 or hashlib.sha256(raw_media).hexdigest() != sha:
                errors.append(f'GET /media/{sha} failed or digest mismatch (HTTP {st_media})')
            else:
                http_media_ok += 1
        http_checks['media_http_verified'] = http_media_ok

        # 5g. Issue one-time export ticket & stream-download ZIP, verify contents + single-use
        st_tick, _, body_tick = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='POST',
            path=f'{API_PREFIX}/export/ticket',
            body_obj={'password': ephemeral_password},
            cookie=cookie_pair,
        )
        if st_tick != 200:
            errors.append(f'POST /export/ticket failed (HTTP {st_tick})')
            return _finalize()
        ticket = json.loads(body_tick.decode('utf-8')).get('ticket')
        if not isinstance(ticket, str) or not ticket:
            errors.append('export ticket missing from response')
            return _finalize()

        st_dl, hdrs_dl, raw_zip = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='GET',
            path=f'{API_PREFIX}/export/download/{ticket}', cookie=cookie_pair,
        )
        if st_dl != 200 or 'application/zip' not in hdrs_dl.get('content-type', ''):
            errors.append(f'GET /export/download failed (HTTP {st_dl})')
            return _finalize()

        # Ticket must be single-use
        st_replay, _, _ = _http_request(
            unix_socket=unix_sock, tcp_port=tcp_port, method='GET',
            path=f'{API_PREFIX}/export/download/{ticket}', cookie=cookie_pair,
        )
        http_checks['export_ticket_single_use'] = st_replay == 403
        if st_replay != 403:
            errors.append(f'export ticket replay was not rejected with 403 (got {st_replay})')

        # Validate streamed ZIP structure, manifest, favorites, Markdown content, and media digests (B5)
        zip_path = work_dir / 'export.zip'
        zip_path.write_bytes(raw_zip)
        zip_summary, zip_errors = verify_export_zip_file(
            zip_path,
            expected_favorites=expected_favorites,
            expected_blob_paths=expected_blob_paths,
            expected_active_ids=pre_active_ids,
            expected_trashed_ids=pre_trashed_ids,
        )
        errors.extend(zip_errors)
        http_checks['export_zip_ok'] = zip_summary['export_zip_ok']
        http_checks['export_zip_bytes'] = len(raw_zip)
        http_checks['export_markdown_verified'] = zip_summary['export_markdown_verified']
        http_checks['export_media_verified'] = zip_summary['export_media_verified']
        http_checks['export_media_expected'] = zip_summary['export_media_expected']

        return _finalize()
    finally:
        if server is not None:
            with contextlib.suppress(OSError):
                server.shutdown()
            with contextlib.suppress(OSError):
                server.server_close()
        if server_thread is not None:
            server_thread.join(timeout=5.0)
        if not keep_temp:
            shutil.rmtree(work_dir, ignore_errors=True)
            if short_sock_dir is not None:
                shutil.rmtree(short_sock_dir, ignore_errors=True)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='Empty-environment bare-metal restore drill for Shiguang favorites vault (M14).'
    )
    p.add_argument('--backup-age', type=Path, required=True, help='Path to encrypted .sqlite3.age backup')
    p.add_argument('--sha256-file', type=Path, default=None, help='Path to .sha256 sidecar (default: <backup-age>.sha256)')
    p.add_argument('--identity-file', type=Path, required=True, help='Path to age decryption private key')
    p.add_argument('--age-bin', default='age', help='Path/name of age binary (injectable for offline tests)')
    p.add_argument('--age-timeout', type=int, default=DEFAULT_AGE_TIMEOUT_SECONDS)
    p.add_argument('--transport', choices=('unix', 'tcp'), default='unix')
    p.add_argument('--rto-seconds', type=int, default=DEFAULT_RTO_SECONDS)
    p.add_argument('--pbkdf2-iterations', type=int, default=10_000)
    p.add_argument('--report-out', type=Path, default=None, help='Optional path to write JSON verification report')
    p.add_argument('--keep-temp', action='store_true', help='Retain temporary restore directory for debugging')
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    rc, report = verify_fav_restore(
        backup_age=args.backup_age,
        identity_file=args.identity_file,
        sha256_file=args.sha256_file,
        age_bin=args.age_bin,
        age_timeout=args.age_timeout,
        transport=args.transport,
        rto_seconds=args.rto_seconds,
        pbkdf2_iterations=args.pbkdf2_iterations,
        keep_temp=args.keep_temp,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.report_out is not None:
        args.report_out.parent.mkdir(parents=True, exist_ok=True)
        args.report_out.write_text(rendered + '\n', encoding='utf-8')
    print(rendered)
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
