"""Low-memory streaming ZIP exporter for favorites vault (M13).

Streams directly to the output writer without holding the entire ZIP archive in RAM
(critical for DO 957 MiB RAM & iPhone browser download stability).

Archive layout:
- manifest.json
- favorites.json
- markdown/<favorite_id>.md (plain text with safe HTML/Markdown escaping)
- media/<sha256>.<ext> (ZIP_STORED, streamed one blob at a time from SQLite)

Never exports sessions, password hashes, cookies, or secrets.
"""
from __future__ import annotations

import json
import sqlite3
import zipfile
from typing import BinaryIO

from .db import FavDatabase, utc_iso
from .media import extension_for_mime, sanitize_http_url


class _NonSeekableCountingWriter:
    """Adapter exposing a non-seekable write-only stream so zipfile writes streaming descriptors."""

    def __init__(self, target: BinaryIO) -> None:
        self._target = target
        self._written = 0

    def write(self, data: bytes | bytearray | memoryview) -> int:
        raw = bytes(data) if not isinstance(data, bytes) else data
        if not raw:
            return 0
        self._target.write(raw)
        self._written += len(raw)
        return len(raw)

    def flush(self) -> None:
        self._target.flush()

    def seekable(self) -> bool:
        return False

    def tell(self) -> int:
        return self._written


def _escape_md_text(text: str) -> str:
    """Escape raw HTML angle brackets so exported Markdown stays strictly plain-text safe."""
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _escape_md_inline(text: str) -> str:
    escaped = _escape_md_text(text)
    return escaped.replace('[', '\\[').replace(']', '\\]')


def render_favorite_markdown(item: dict[str, object], media_entries: list[dict[str, object]]) -> str:
    """Render a favorite record + current snapshot into safe plain-text Markdown."""
    payload = item.get('payload') if isinstance(item.get('payload'), dict) else {}
    title = str(item.get('title') or payload.get('title') or item.get('item_id') or '未命名收藏').strip()
    lines: list[str] = [f'# {_escape_md_text(title)}', '']

    meta_pairs = [
        ('Favorite ID', str(item.get('favorite_id') or '')),
        ('Item ID', str(item.get('item_id') or '')),
        ('Type', str(item.get('item_type') or '')),
        ('State', str(item.get('state') or '')),
        ('Completeness', str(item.get('completeness') or '')),
        ('Capture Source', str(item.get('capture_source') or '')),
        ('Orig Status', str(item.get('orig_status') or '')),
        ('Source', str(item.get('source_name') or item.get('source_id') or '')),
        ('Published At', str(item.get('published_at') or '')),
        ('Saved At', str(item.get('saved_at') or '')),
        ('Captured At', str(item.get('captured_at') or '')),
    ]
    for label, val in meta_pairs:
        if val:
            lines.append(f'- **{label}**: {_escape_md_text(val)}')

    safe_url = sanitize_http_url(item.get('canonical_url') or payload.get('canonical_url'))
    if safe_url:
        lines.append(f'- **Link**: <{safe_url}>')
    lines.append('')

    summary = str(payload.get('summary') or '').strip()
    if summary:
        lines.extend(['## 摘要', '', _escape_md_text(summary), ''])

    media_by_ord = {int(m['ord']): m for m in media_entries if isinstance(m.get('ord'), int)}
    blocks = payload.get('blocks') if isinstance(payload.get('blocks'), list) else []
    body = str(payload.get('body') or '').strip()

    if blocks:
        lines.extend(['## 正文', ''])
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            btype = blk.get('type')
            if btype == 'p':
                lines.extend([_escape_md_text(str(blk.get('text') or '')), ''])
            elif btype == 'h':
                lines.extend([f'### {_escape_md_text(str(blk.get("text") or ""))}', ''])
            elif btype == 'quote':
                qtext = _escape_md_text(str(blk.get('text') or ''))
                for qline in qtext.splitlines() or ['']:
                    lines.append(f'> {qline}')
                lines.append('')
            elif btype == 'pre':
                code_text = str(blk.get('text') or '').replace('```', '``\\`')
                lines.extend(['```text', code_text, '```', ''])
            elif btype == 'ul':
                for entry in blk.get('items') or ():
                    lines.append(f'- {_escape_md_text(str(entry))}')
                lines.append('')
            elif btype == 'ol':
                for idx, entry in enumerate(blk.get('items') or (), start=1):
                    lines.append(f'{idx}. {_escape_md_text(str(entry))}')
                lines.append('')
            elif btype == 'hr':
                lines.extend(['---', ''])
            elif btype == 'img':
                mord = blk.get('media_ord')
                mref = media_by_ord.get(mord) if isinstance(mord, int) else None
                alt = _escape_md_inline(str(blk.get('alt') or '图片'))
                if mref and mref.get('export_path'):
                    lines.extend([f'![{alt}](../{mref["export_path"]})', ''])
                elif mref and mref.get('orig_safe_url'):
                    lines.extend([f'- 图片（外链未拉取）: {alt} ({mref["orig_safe_url"]})', ''])
                else:
                    lines.extend([f'- 图片（未固化）: {alt}', ''])
    elif body:
        lines.extend(['## 正文', '', _escape_md_text(body), ''])

    quote = payload.get('quote') if isinstance(payload.get('quote'), dict) else None
    if quote and str(quote.get('text') or '').strip():
        lines.extend(['## 引用', ''])
        for qline in _escape_md_text(str(quote['text'])).splitlines():
            lines.append(f'> {qline}')
        lines.append('')

    orig = payload.get('orig') if isinstance(payload.get('orig'), dict) else None
    if orig:
        lines.extend(['## 原文', ''])
        if orig.get('title'):
            lines.extend([f'### {_escape_md_text(str(orig["title"]))}', ''])
        if orig.get('summary'):
            lines.extend([_escape_md_text(str(orig['summary'])), ''])
        for para in orig.get('texts') or ():
            if isinstance(para, str) and para.strip():
                lines.extend([_escape_md_text(para), ''])

    non_block_media = [m for m in media_entries if m.get('role') != 'block']
    if non_block_media:
        lines.extend(['## 附件图片', ''])
        for m in non_block_media:
            cap = _escape_md_inline(str(m.get('caption') or m.get('role') or 'media'))
            if m.get('export_path'):
                lines.append(f'![{cap}](../{m["export_path"]})')
            elif m.get('orig_safe_url'):
                lines.append(f'- {cap} ({m["status"]}): <{m["orig_safe_url"]}>')
            else:
                lines.append(f'- {cap} ({m["status"]})')
        lines.append('')

    return '\n'.join(lines).rstrip() + '\n'


def _load_export_records(conn: sqlite3.Connection) -> tuple[int, list[dict[str, object]], dict[str, str]]:
    rev_row = conn.execute("SELECT value FROM schema_meta WHERE key = 'server_rev'").fetchone()
    server_rev = int(rev_row['value']) if rev_row else 0

    rows = conn.execute(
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
        ORDER BY f.updated_at DESC, f.favorite_id DESC
        """
    ).fetchall()

    records: list[dict[str, object]] = []
    blob_paths: dict[str, str] = {}

    for row in rows:
        snap_id = str(row['snapshot_id'])
        media_rows = conn.execute(
            """
            SELECT sm.ord, sm.role, sm.block_index, sm.blob_sha256, sm.caption,
                   sm.orig_safe_url, sm.status, mb.mime, mb.byte_size, mb.width, mb.height
            FROM snapshot_media sm
            LEFT JOIN media_blobs mb ON mb.sha256 = sm.blob_sha256
            WHERE sm.snapshot_id = ?
            ORDER BY sm.ord ASC
            """,
            (snap_id,),
        ).fetchall()

        media_list: list[dict[str, object]] = []
        for mr in media_rows:
            sha = mr['blob_sha256']
            mime = mr['mime']
            export_path = ''
            if sha and mime:
                ext = extension_for_mime(str(mime))
                export_path = f'media/{sha}.{ext}'
                blob_paths[str(sha)] = export_path
            media_list.append({
                'ord': int(mr['ord']),
                'role': str(mr['role']),
                'block_index': mr['block_index'],
                'blob_sha256': sha,
                'mime': mime,
                'byte_size': mr['byte_size'],
                'width': mr['width'],
                'height': mr['height'],
                'caption': str(mr['caption'] or ''),
                'orig_safe_url': str(mr['orig_safe_url'] or ''),
                'status': str(mr['status']),
                'export_path': export_path,
            })

        try:
            payload = json.loads(str(row['payload_json']))
        except json.JSONDecodeError:
            payload = {}

        records.append({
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
            'snapshot_seq': int(row['snapshot_seq']),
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
            'payload': payload,
            'media': media_list,
        })

    return server_rev, records, blob_paths


def stream_export_zip(db: FavDatabase, target: BinaryIO, *, now_ts: float) -> int:
    """Stream a complete favorites vault ZIP directly into ``target``.

    Returns total bytes written.
    """
    writer = _NonSeekableCountingWriter(target)
    exported_at = utc_iso(now_ts)

    with db.read_connection() as conn:
        server_rev, records, blob_paths = _load_export_records(conn)
        active_count = sum(1 for r in records if r['state'] == 'active')
        trashed_count = sum(1 for r in records if r['state'] == 'trashed')

        manifest = {
            'schema': 'rebang.fav-export/1',
            'exported_at': exported_at,
            'server_rev': server_rev,
            'counts': {
                'total_favorites': len(records),
                'active': active_count,
                'trashed': trashed_count,
                'media_blobs': len(blob_paths),
            },
        }

        with zipfile.ZipFile(writer, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                'manifest.json',
                (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8'),
            )
            zf.writestr(
                'favorites.json',
                (json.dumps(
                    {'schema': 'rebang.fav-export-items/1', 'exported_at': exported_at, 'items': records},
                    ensure_ascii=False,
                    indent=2,
                ) + '\n').encode('utf-8'),
            )

            for rec in records:
                fav_id = str(rec['favorite_id'])
                media_entries = rec['media'] if isinstance(rec.get('media'), list) else []
                md = render_favorite_markdown(rec, media_entries)
                zf.writestr(f'markdown/{fav_id}.md', md.encode('utf-8'))

            # Stream media blobs one row at a time with ZIP_STORED (images already compressed)
            for sha in sorted(blob_paths):
                row = conn.execute('SELECT data FROM media_blobs WHERE sha256 = ?', (sha,)).fetchone()
                if row is None:
                    continue
                zf.writestr(blob_paths[sha], bytes(row['data']), compress_type=zipfile.ZIP_STORED)

    writer.flush()
    return writer.tell()
