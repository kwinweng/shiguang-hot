"""Low-memory streaming ZIP exporter for favorites vault (B1/B7/B8/M13).

Streams directly to the output writer using O(1) memory per favorite (never loads
all records or serializes favorites.json as one string in RAM, fitting DO 957 MiB RAM).

Error safety (B7):
- Does NOT finalize the ZIP Central Directory / EOCD if any exception occurs mid-stream,
  so a failed export can never masquerade as a valid truncated archive.
- Uses short autocommit single-row reads after capturing immutable (favorite_id, snapshot_id)
  pairs so concurrent writes (e.g. POST /ops/save) are never blocked during slow downloads.

Markdown safety (B8):
- Escapes all HTML angle brackets, Markdown syntax punctuation, line-start block markers,
  and bare autolink patterns; collapses headings/titles/alt text to single line; percent-encodes
  all delimiter characters in safe http(s) URLs.

Never exports sessions, password hashes, cookies, or secrets.
"""
from __future__ import annotations

import json
import re
import sqlite3
import zipfile
from typing import BinaryIO

from .db import FavDatabase, utc_iso
from .media import extension_for_mime, sanitize_http_url

_MD_SPECIAL_RE = re.compile(r'([\\`*_[\]()!#|~])')
_MD_LINE_LEAD_RE = re.compile(r'^([ \t]*)([-+=])', re.MULTILINE)
_MD_OL_LEAD_RE = re.compile(r'^([ \t]*\d+)([.)])', re.MULTILINE)
_MD_AUTOLINK_RE = re.compile(r'(?i)(https?):(//)|\b(www)\.')
_CTRL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_BACKTICK_RUN_RE = re.compile(r'`+')
_URL_MD_ENCODE_TABLE = str.maketrans({
    '<': '%3C',
    '>': '%3E',
    '(': '%28',
    ')': '%29',
    '[': '%5B',
    ']': '%5D',
    '"': '%22',
    "'": '%27',
    '`': '%60',
    ' ': '%20',
})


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


def _escape_md_text(text: str, *, single_line: bool = False) -> str:
    """Strictly escape HTML and Markdown syntax so untrusted text cannot inject links/images/markup (B8)."""
    cleaned = text.replace('\r\n', '\n').replace('\r', '\n')
    cleaned = _CTRL_CHARS_RE.sub('', cleaned)
    if single_line:
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    # Escape HTML first so angle brackets and entities are inert
    cleaned = cleaned.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    # Backslash-escape all Markdown inline/block punctuation
    cleaned = _MD_SPECIAL_RE.sub(r'\\\1', cleaned)
    # Neutralize bare GFM URL autolinks in plain text
    cleaned = _MD_AUTOLINK_RE.sub(
        lambda m: f'{m.group(1)}\\:{m.group(2)}' if m.group(1) else f'{m.group(3)}\\.',
        cleaned,
    )
    if not single_line:
        cleaned = _MD_LINE_LEAD_RE.sub(r'\1\\\2', cleaned)
        cleaned = _MD_OL_LEAD_RE.sub(r'\1\\\2', cleaned)
    return cleaned


def _safe_md_url(value: object) -> str:
    """Validate http(s) URL and percent-encode all Markdown/HTML delimiter chars (B8)."""
    safe = sanitize_http_url(value)
    if not safe:
        return ''
    return safe.translate(_URL_MD_ENCODE_TABLE)


def _fenced_code_lines(code_text: str) -> list[str]:
    """Wrap raw preformatted code in a backtick fence longer than any run inside the content."""
    cleaned = code_text.replace('\r\n', '\n').replace('\r', '\n')
    cleaned = _CTRL_CHARS_RE.sub('', cleaned)
    runs = _BACKTICK_RUN_RE.findall(cleaned)
    fence_len = max(3, max((len(r) for r in runs), default=0) + 1)
    fence = '`' * fence_len
    return [f'{fence}text', cleaned, fence, '']


def render_favorite_markdown(item: dict[str, object], media_entries: list[dict[str, object]]) -> str:
    """Render a favorite record + snapshot into strictly safe plain-text Markdown (B1/B8)."""
    payload = item.get('payload') if isinstance(item.get('payload'), dict) else {}
    title = str(item.get('title') or payload.get('title') or item.get('item_id') or '未命名收藏').strip()
    lines: list[str] = [f'# {_escape_md_text(title, single_line=True)}', '']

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
            lines.append(f'- **{label}**: {_escape_md_text(val, single_line=True)}')

    safe_url = _safe_md_url(item.get('canonical_url') or payload.get('canonical_url'))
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
                lines.extend([f'### {_escape_md_text(str(blk.get("text") or ""), single_line=True)}', ''])
            elif btype == 'quote':
                qtext = _escape_md_text(str(blk.get('text') or ''))
                for qline in qtext.splitlines() or ['']:
                    lines.append(f'> {qline}')
                lines.append('')
            elif btype == 'pre':
                lines.extend(_fenced_code_lines(str(blk.get('text') or '')))
            elif btype == 'ul':
                for entry in blk.get('items') or ():
                    lines.append(f'- {_escape_md_text(str(entry), single_line=True)}')
                lines.append('')
            elif btype == 'ol':
                for idx, entry in enumerate(blk.get('items') or (), start=1):
                    lines.append(f'{idx}. {_escape_md_text(str(entry), single_line=True)}')
                lines.append('')
            elif btype == 'hr':
                lines.extend(['---', ''])
            elif btype == 'img':
                mord = blk.get('media_ord')
                mref = media_by_ord.get(mord) if isinstance(mord, int) else None
                alt = _escape_md_text(str(blk.get('alt') or '图片'), single_line=True)
                if mref and mref.get('export_path'):
                    lines.extend([f'![{alt}](../{mref["export_path"]})', ''])
                elif mref and mref.get('orig_safe_url'):
                    murl = _safe_md_url(mref.get('orig_safe_url'))
                    if murl:
                        lines.extend([f'- 图片（外链未拉取）: {alt} <{murl}>', ''])
                    else:
                        lines.extend([f'- 图片（外链未拉取）: {alt}', ''])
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
        if isinstance(orig.get('title'), str) and orig['title'].strip():
            lines.extend([f'### {_escape_md_text(orig["title"], single_line=True)}', ''])
        if isinstance(orig.get('summary'), str) and orig['summary'].strip():
            lines.extend([_escape_md_text(orig['summary']), ''])
        if isinstance(orig.get('body'), str) and orig['body'].strip():
            lines.extend([_escape_md_text(orig['body']), ''])
        for para in orig.get('texts') or ():
            if isinstance(para, str) and para.strip():
                lines.extend([_escape_md_text(para), ''])

    non_block_media = [m for m in media_entries if m.get('role') != 'block']
    if non_block_media:
        lines.extend(['## 附件图片', ''])
        for m in non_block_media:
            cap = _escape_md_text(str(m.get('caption') or m.get('role') or 'media'), single_line=True)
            status_str = _escape_md_text(str(m.get('status') or ''), single_line=True)
            if m.get('export_path'):
                lines.append(f'![{cap}](../{m["export_path"]})')
            elif m.get('orig_safe_url'):
                murl = _safe_md_url(m.get('orig_safe_url'))
                if murl:
                    lines.append(f'- {cap} \\({status_str}\\): <{murl}>')
                else:
                    lines.append(f'- {cap} \\({status_str}\\)')
            else:
                lines.append(f'- {cap} \\({status_str}\\)')
        lines.append('')

    return '\n'.join(lines).rstrip() + '\n'


def _load_export_index(db: FavDatabase) -> tuple[int, list[tuple[str, str, str]], dict[str, str]]:
    """Capture a lightweight, consistent index of (favorite_id, snapshot_id, state) and media paths.

    Holds the read connection only for the brief metadata scan (no payload_json or BLOBs loaded),
    keeping memory tiny and avoiding blocking concurrent SQLite writers during slow downloads.
    """
    with db.read_connection() as conn:
        rev_row = conn.execute("SELECT value FROM schema_meta WHERE key = 'server_rev'").fetchone()
        server_rev = int(rev_row['value']) if rev_row else 0

        fav_rows = conn.execute(
            """
            SELECT f.favorite_id, s.snapshot_id, f.state
            FROM favorites f
            JOIN snapshots s ON s.favorite_id = f.favorite_id AND s.is_current = 1
            ORDER BY f.updated_at DESC, f.favorite_id DESC
            """
        ).fetchall()
        fav_index = [(str(r['favorite_id']), str(r['snapshot_id']), str(r['state'])) for r in fav_rows]

        blob_rows = conn.execute(
            """
            SELECT DISTINCT sm.blob_sha256, mb.mime
            FROM snapshots s
            JOIN snapshot_media sm ON sm.snapshot_id = s.snapshot_id
            JOIN media_blobs mb ON mb.sha256 = sm.blob_sha256
            WHERE s.is_current = 1 AND sm.blob_sha256 IS NOT NULL
            ORDER BY sm.blob_sha256 ASC
            """
        ).fetchall()
        blob_paths = {
            str(r['blob_sha256']): f"media/{r['blob_sha256']}.{extension_for_mime(str(r['mime']))}"
            for r in blob_rows
        }
    return server_rev, fav_index, blob_paths


def _fetch_single_export_record(
    conn: sqlite3.Connection, favorite_id: str, snapshot_id: str
) -> dict[str, object] | None:
    """Fetch exactly one favorite + its pinned snapshot and media metadata in autocommit mode."""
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
        JOIN snapshots s ON s.snapshot_id = ? AND s.favorite_id = f.favorite_id
        WHERE f.favorite_id = ?
        """,
        (snapshot_id, favorite_id),
    ).fetchone()
    if row is None:
        return None

    media_rows = conn.execute(
        """
        SELECT sm.ord, sm.role, sm.block_index, sm.blob_sha256, sm.caption,
               sm.orig_safe_url, sm.status, mb.mime, mb.byte_size, mb.width, mb.height
        FROM snapshot_media sm
        LEFT JOIN media_blobs mb ON mb.sha256 = sm.blob_sha256
        WHERE sm.snapshot_id = ?
        ORDER BY sm.ord ASC
        """,
        (snapshot_id,),
    ).fetchall()

    media_list: list[dict[str, object]] = []
    for mr in media_rows:
        sha = mr['blob_sha256']
        mime = mr['mime']
        export_path = f'media/{sha}.{extension_for_mime(str(mime))}' if (sha and mime) else ''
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

    return {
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
    }


def stream_export_zip(db: FavDatabase, target: BinaryIO, *, now_ts: float) -> int:
    """Stream a complete favorites vault ZIP directly into ``target`` with O(1) memory (B7).

    If any error occurs mid-stream, aborts WITHOUT writing the ZIP Central Directory/EOCD
    so callers never receive a deceptively valid truncated archive.
    """
    writer = _NonSeekableCountingWriter(target)
    exported_at = utc_iso(now_ts)
    server_rev, fav_index, blob_paths = _load_export_index(db)

    active_count = sum(1 for _, _, st in fav_index if st == 'active')
    trashed_count = sum(1 for _, _, st in fav_index if st == 'trashed')
    manifest = {
        'schema': 'rebang.fav-export/1',
        'exported_at': exported_at,
        'server_rev': server_rev,
        'counts': {
            'total_favorites': len(fav_index),
            'active': active_count,
            'trashed': trashed_count,
            'media_blobs': len(blob_paths),
        },
    }

    zf = zipfile.ZipFile(writer, mode='w', compression=zipfile.ZIP_DEFLATED)
    completed = False
    conn = db.connect(readonly=True)
    try:
        # 1. manifest.json
        zf.writestr(
            'manifest.json',
            (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8'),
        )

        # 2. favorites.json streamed one favorite at a time via zf.open(..., 'w')
        header_prefix = (
            '{"schema":"rebang.fav-export-items/1","exported_at":'
            + json.dumps(exported_at, ensure_ascii=False)
            + ',"items":['
        ).encode('utf-8')
        with zf.open('favorites.json', 'w') as fj:
            fj.write(header_prefix)
            wrote_any = False
            for fav_id, snap_id, _state in fav_index:
                rec = _fetch_single_export_record(conn, fav_id, snap_id)
                if rec is None:
                    continue
                if wrote_any:
                    fj.write(b',')
                fj.write(json.dumps(rec, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
                wrote_any = True
                del rec
            fj.write(b']}\n')

        # 3. markdown/<favorite_id>.md streamed one favorite at a time
        for fav_id, snap_id, _state in fav_index:
            rec = _fetch_single_export_record(conn, fav_id, snap_id)
            if rec is None:
                continue
            media_entries = rec['media'] if isinstance(rec.get('media'), list) else []
            md = render_favorite_markdown(rec, media_entries)
            zf.writestr(f'markdown/{fav_id}.md', md.encode('utf-8'))
            del rec, md

        # 4. media/<sha256>.<ext> streamed one blob at a time (ZIP_STORED)
        for sha in sorted(blob_paths):
            row = conn.execute('SELECT data FROM media_blobs WHERE sha256 = ?', (sha,)).fetchone()
            if row is None:
                continue
            blob_data = bytes(row['data'])
            zi = zipfile.ZipInfo(blob_paths[sha])
            zi.compress_type = zipfile.ZIP_STORED
            with zf.open(zi, 'w') as mf:
                mf.write(blob_data)
            del blob_data

        zf.close()
        writer.flush()
        completed = True
        return writer.tell()
    finally:
        conn.close()
        if not completed:
            # Detach stream so ZipFile.__del__ never writes a Central Directory / EOCD on GC (B7)
            zf.fp = None
            zf._writing = False  # type: ignore[attr-defined]
