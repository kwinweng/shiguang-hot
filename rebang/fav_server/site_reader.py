"""Zero-network, dir_fd -> rebang/ O_NOFOLLOW safe static site snapshot engine (M1/M10/M13/K2).

Reads strictly from local static site trees (site_live and site_prev) using:
- os.open(tree_root, O_RDONLY | O_DIRECTORY) -> os.open('rebang', O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=tree_fd)
- Strict path whitelist regexes + per-component O_NOFOLLOW traversal
- publication_id / (built_at, blogger_revision) consistency verification
- Single clean retry on transient ENOENT during news-sync.sh swap; never emits partial snapshots
- Pure Python 3.10 stdlib image header parsing; zero network imports or outbound requests
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .config import MAX_SINGLE_IMAGE_BYTES, MAX_SITE_JSON_BYTES, FavConfig
from .media import parse_image_header, sanitize_http_url, validate_media_rel

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
_ROOT_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_CLOEXEC', 0)
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)

_CHANNEL_TARGET_RE = re.compile(
    r'^channel/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/(?:page-[1-9]\d{0,5}|merged)\.json$'
)
_BLOGGER_TARGET_RE = re.compile(
    r'^blogger/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/page-[1-9]\d{0,5}\.json$'
)
_ORIG_REF_RE = re.compile(r'^[0-9a-f]{32}$')
_HOT_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_ALLOWED_EMBED_HOSTS = frozenset(('www.youtube-nocookie.com',))


@dataclass(frozen=True)
class CapturedMediaBlob:
    sha256: str
    mime: str
    byte_size: int
    width: int
    height: int
    data: bytes


@dataclass(frozen=True)
class CapturedMediaRef:
    ord: int
    role: str  # 'cover' | 'block' | 'blogger_media' | 'quote_media'
    block_index: int | None
    blob_sha256: str | None
    caption: str
    orig_safe_url: str
    status: str  # 'saved' | 'remote_not_fetched' | 'over_limit' | 'missing_in_site' | 'invalid_format'


@dataclass(frozen=True)
class CapturedSnapshot:
    item_type: str  # 'news' | 'post' | 'hot'
    item_id: str
    canonical_url: str
    capture_source: str  # 'site_live' | 'site_prev'
    completeness: str
    orig_status: str
    media_saved_count: int
    media_total_count: int
    publication_id: str | None
    blogger_revision: str | None
    title: str
    source_id: str
    source_name: str
    platform: str
    author_name: str
    author_handle: str
    published_at: str
    time_kind: str
    payload: dict[str, object]
    media_refs: tuple[CapturedMediaRef, ...] = field(default_factory=tuple)
    blobs: tuple[CapturedMediaBlob, ...] = field(default_factory=tuple)


class _TransientTreeError(Exception):
    """Raised when a tree disappears or shifts mid-read (e.g. concurrent news-sync swap)."""


def _dir_fingerprint(fd: int) -> tuple[int, int, int, int]:
    st = os.fstat(fd)
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)


def _stat_rel_dir_fp(base_fd: int, segments: tuple[str, ...]) -> tuple[int, int, int, int] | None:
    """Return (st_dev, st_ino, st_mtime_ns, st_ctime_ns) for a relative directory without following symlinks."""
    cur_fd = base_fd
    owned_fd: int | None = None
    try:
        for seg in segments:
            try:
                nxt = os.open(seg, _DIR_FLAGS, dir_fd=cur_fd)
            except OSError:
                return None
            if owned_fd is not None:
                os.close(owned_fd)
            owned_fd = nxt
            cur_fd = nxt
        return _dir_fingerprint(cur_fd)
    finally:
        if owned_fd is not None:
            os.close(owned_fd)


class _RebangTreeHandle:
    """Context manager holding a verified dir_fd anchored at <tree_root>/rebang."""

    def __init__(self, tree_root: Path, *, settle_seconds: float = 0.05) -> None:
        self.tree_root = Path(tree_root)
        self.settle_seconds = max(0.0, float(settle_seconds))
        self.rebang_fd: int | None = None
        self._rebang_stat_id: tuple[int, int] | None = None
        self._initial_dir_fps: dict[tuple[str, ...], tuple[int, int, int, int] | None] = {}

    def __enter__(self) -> _RebangTreeHandle:
        tree_fd = os.open(self.tree_root, _ROOT_DIR_FLAGS)
        try:
            self.rebang_fd = os.open('rebang', _DIR_FLAGS, dir_fd=tree_fd)
            rebang_fp = _dir_fingerprint(self.rebang_fd)
            self._rebang_stat_id = (rebang_fp[0], rebang_fp[1])
            self._initial_dir_fps = {
                (): rebang_fp,
                ('data',): _stat_rel_dir_fp(self.rebang_fd, ('data',)),
                ('media',): _stat_rel_dir_fp(self.rebang_fd, ('media',)),
                ('data', 'orig'): _stat_rel_dir_fp(self.rebang_fd, ('data', 'orig')),
            }
        finally:
            os.close(tree_fd)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.rebang_fd is not None:
            os.close(self.rebang_fd)
            self.rebang_fd = None
        self._rebang_stat_id = None
        self._initial_dir_fps = {}

    def _capture_integrity_snapshot(
        self,
        *,
        require_media_dir: bool,
        require_orig_dir: bool,
        extra_parent_dirs: tuple[str, ...] | None,
    ) -> tuple[object, ...] | None:
        if self.rebang_fd is None or self._rebang_stat_id is None:
            return None
        # 1. Confirm tree_root/rebang still resolves to the exact same (st_dev, st_ino) & mtime/ctime
        try:
            tree_fd = os.open(self.tree_root, _ROOT_DIR_FLAGS)
        except OSError:
            return None
        try:
            try:
                fresh_fd = os.open('rebang', _DIR_FLAGS, dir_fd=tree_fd)
            except OSError:
                return None
            try:
                fresh_fp = _dir_fingerprint(fresh_fd)
                if (fresh_fp[0], fresh_fp[1]) != self._rebang_stat_id:
                    return None
                if fresh_fp != self._initial_dir_fps.get(()):
                    return None
            finally:
                os.close(fresh_fd)
        finally:
            os.close(tree_fd)

        # 2. Confirm data/, meta.json, id-index.json and watched top-level dirs are present and unmodified
        data_fp = _stat_rel_dir_fp(self.rebang_fd, ('data',))
        if data_fp is None or data_fp != self._initial_dir_fps.get(('data',)):
            return None

        try:
            data_fd = os.open('data', _DIR_FLAGS, dir_fd=self.rebang_fd)
        except OSError:
            return None
        manifest_fps: list[tuple[int, int, int, int]] = []
        try:
            for fname in ('meta.json', 'id-index.json'):
                try:
                    st = os.stat(fname, dir_fd=data_fd, follow_symlinks=False)
                except OSError:
                    return None
                if not stat.S_ISREG(st.st_mode):
                    return None
                manifest_fps.append((st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns))
        finally:
            os.close(data_fd)

        media_fp = _stat_rel_dir_fp(self.rebang_fd, ('media',))
        init_media_fp = self._initial_dir_fps.get(('media',))
        if require_media_dir and media_fp is None:
            return None
        if init_media_fp is not None and media_fp != init_media_fp:
            return None

        orig_fp = _stat_rel_dir_fp(self.rebang_fd, ('data', 'orig'))
        init_orig_fp = self._initial_dir_fps.get(('data', 'orig'))
        if require_orig_dir and orig_fp is None:
            return None
        if init_orig_fp is not None and orig_fp != init_orig_fp:
            return None

        ancestor_fps: list[tuple[int, int, int, int]] = []
        if extra_parent_dirs:
            for depth in range(1, len(extra_parent_dirs) + 1):
                fp = _stat_rel_dir_fp(self.rebang_fd, extra_parent_dirs[:depth])
                if fp is None:
                    return None
                ancestor_fps.append(fp)

        return (fresh_fp, data_fp, tuple(manifest_fps), media_fp, orig_fp, tuple(ancestor_fps))

    def verify_tree_intact(
        self,
        *,
        require_media_dir: bool = False,
        require_orig_dir: bool = False,
        extra_parent_dirs: tuple[str, ...] | None = None,
        settle: bool = False,
    ) -> bool:
        """Confirm <tree_root>/rebang is intact and not undergoing concurrent shutil.rmtree (B2/M10).

        When ``settle=True`` (triggered only on unexpected ENOENT for referenced media/orig),
        waits a brief stabilization window and re-verifies directory fingerprints so an in-progress
        rmtree deleting sibling files inside media/ or data/orig/ is caught and never commits a
        partial snapshot.
        """
        first = self._capture_integrity_snapshot(
            require_media_dir=require_media_dir,
            require_orig_dir=require_orig_dir,
            extra_parent_dirs=extra_parent_dirs,
        )
        if first is None:
            return False
        if settle and self.settle_seconds > 0:
            time.sleep(self.settle_seconds)
            second = self._capture_integrity_snapshot(
                require_media_dir=require_media_dir,
                require_orig_dir=require_orig_dir,
                extra_parent_dirs=extra_parent_dirs,
            )
            if second is None or second != first:
                return False
        return True

    def read_file_segments(self, segments: tuple[str, ...], *, max_bytes: int) -> bytes | None:
        """Open and read a regular file relative to rebang_fd using per-segment O_NOFOLLOW.

        Returns None if missing, or raises _TransientTreeError on unexpected IO races,
        or ValueError if symlink/non-regular/oversized.
        """
        if self.rebang_fd is None or not segments:
            raise ValueError('invalid tree handle or path')
        for seg in segments:
            if not seg or seg in ('.', '..') or '/' in seg or '\\' in seg or '\x00' in seg:
                raise ValueError('unsafe path segment')

        cur_fd = self.rebang_fd
        owned_dir_fd: int | None = None
        try:
            for part in segments[:-1]:
                try:
                    nxt_fd = os.open(part, _DIR_FLAGS, dir_fd=cur_fd)
                except FileNotFoundError:
                    return None
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise ValueError('symlink or non-directory rejected') from None
                    raise _TransientTreeError(str(exc)) from None
                if owned_dir_fd is not None:
                    os.close(owned_dir_fd)
                owned_dir_fd = nxt_fd
                cur_fd = nxt_fd

            try:
                file_fd = os.open(segments[-1], _FILE_FLAGS, dir_fd=cur_fd)
            except FileNotFoundError:
                return None
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.EISDIR, errno.ENOTDIR):
                    raise ValueError('symlink or non-regular file rejected') from None
                raise _TransientTreeError(str(exc)) from None

            try:
                st = os.fstat(file_fd)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError('not a regular file')
                if st.st_size > max_bytes:
                    raise OverflowError('file exceeds max_bytes')
                chunks: list[bytes] = []
                total = 0
                while True:
                    buf = os.read(file_fd, 65536)
                    if not buf:
                        break
                    total += len(buf)
                    if total > max_bytes:
                        raise OverflowError('file grew beyond max_bytes')
                    chunks.append(buf)
                return b''.join(chunks)
            finally:
                os.close(file_fd)
        finally:
            if owned_dir_fd is not None:
                os.close(owned_dir_fd)

    def read_json_segments(self, segments: tuple[str, ...]) -> tuple[str, object] | None:
        raw = self.read_file_segments(segments, max_bytes=MAX_SITE_JSON_BYTES)
        if raw is None:
            return None
        text = raw.decode('utf-8')
        return text, json.loads(text)


def _hot_id_js(url: str) -> str:
    """Match web-v11/app.js hotIdOf(href) hash for compatibility with frontend hot IDs."""
    h = 0
    for ch in url:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    digits = '0123456789abcdefghijklmnopqrstuvwxyz'
    if h == 0:
        return 'hot-0'
    out: list[str] = []
    n = h
    while n:
        n, rem = divmod(n, 36)
        out.append(digits[rem])
    return 'hot-' + ''.join(reversed(out))


def _str_field(obj: dict[str, object], key: str, *, max_len: int = 8192) -> str:
    val = obj.get(key)
    if not isinstance(val, str):
        return ''
    return val.strip()[:max_len]


def _sanitize_embed_url(url: object) -> str:
    safe = sanitize_http_url(url)
    if not safe:
        return ''
    host = (urlsplit(safe).hostname or '').lower()
    return safe if host in _ALLOWED_EMBED_HOSTS else ''


def _validate_target_path(target: object) -> tuple[str, tuple[str, ...]] | None:
    """Validate an id-index.json relative target path under rebang/data/."""
    if not isinstance(target, str) or not target or '\\' in target or '\x00' in target:
        return None
    if target == 'meta.json':
        return ('meta', ('data', 'meta.json'))
    if target.startswith('channel/world/'):
        return None
    m_ch = _CHANNEL_TARGET_RE.fullmatch(target)
    if m_ch:
        parts = ('data', *target.split('/'))
        return ('channel', parts)
    m_bl = _BLOGGER_TARGET_RE.fullmatch(target)
    if m_bl:
        parts = ('data', *target.split('/'))
        return ('blogger', parts)
    return None


def _find_item_in_meta_banners(meta: dict[str, object], item_id: str) -> dict[str, object] | None:
    channels = meta.get('channels')
    if not isinstance(channels, list):
        return None
    for ch in channels:
        if not isinstance(ch, dict):
            continue
        for entry in ch.get('banner') or ():
            if isinstance(entry, dict) and entry.get('id') == item_id:
                return entry
    return None


def _is_plain_orig_doc(doc: object, item_id: str) -> bool:
    if not isinstance(doc, dict):
        return False
    if doc.get('v') != 1 or doc.get('id') != item_id:
        return False
    has_content = False
    for key in ('title', 'summary', 'body'):
        if key in doc and doc[key] is not None:
            if not isinstance(doc[key], str):
                return False
            if doc[key].strip():
                has_content = True
    if 'texts' in doc and doc['texts'] is not None:
        texts = doc['texts']
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            return False
        if any(t.strip() for t in texts):
            has_content = True
    return has_content


def _load_verified_orig(handle: _RebangTreeHandle, item_id: str, orig_ref: str) -> dict[str, object] | None:
    if not _ORIG_REF_RE.fullmatch(orig_ref):
        return None
    try:
        loaded = handle.read_json_segments(('data', 'orig', f'{orig_ref}.json'))
    except (ValueError, OverflowError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if loaded is None:
        # B2: distinguish genuinely missing orig file from half-deleted or swapping tree
        if not handle.verify_tree_intact(
            require_orig_dir=True,
            extra_parent_dirs=('data', 'orig'),
            settle=True,
        ):
            raise _TransientTreeError('site tree removed, half-deleted, or unstable before orig read')
        return None
    raw_text, doc = loaded
    expected = hashlib.sha256(f'{item_id}\0{raw_text}'.encode()).hexdigest()[:32]
    if expected != orig_ref:
        return None
    if not _is_plain_orig_doc(doc, item_id):
        return None
    assert isinstance(doc, dict)
    result: dict[str, object] = {
        'v': 1,
        'id': item_id,
    }
    if isinstance(doc.get('title'), str):
        result['title'] = doc['title']
    if isinstance(doc.get('summary'), str):
        result['summary'] = doc['summary']
    if isinstance(doc.get('body'), str):
        result['body'] = doc['body']
    if isinstance(doc.get('texts'), list):
        result['texts'] = list(doc['texts'])
    return result


def _collect_media_candidates(item: dict[str, object]) -> list[tuple[str, int | None, str, str]]:
    """Collect media references in strict K2 priority order:
    1. Body images (blocks img + blogger.media)
    2. Cover image (item.image, deduplicated)
    3. Quote media (blogger.quote.media, deduplicated)

    Returns tuples of ``(role, block_index, raw_src_or_url, caption)``.
    """
    candidates: list[tuple[str, int | None, str, str]] = []
    seen_sources: set[str] = set()

    def _add(role: str, block_index: int | None, raw_src: object, caption: object = '') -> None:
        if not isinstance(raw_src, str):
            return
        src = raw_src.strip()
        if not src or src in seen_sources:
            return
        seen_sources.add(src)
        cap = caption.strip()[:512] if isinstance(caption, str) else ''
        candidates.append((role, block_index, src, cap))

    # 1a. Article body image blocks
    blocks = item.get('blocks')
    if isinstance(blocks, list):
        for idx, blk in enumerate(blocks):
            if isinstance(blk, dict) and blk.get('type') == 'img':
                _add('block', idx, blk.get('src'), blk.get('alt') or '')

    # 1b. Blogger post media
    blogger = item.get('blogger') if isinstance(item.get('blogger'), dict) else None
    if blogger is not None:
        b_media = blogger.get('media')
        if isinstance(b_media, list):
            for entry in b_media:
                if not isinstance(entry, dict):
                    continue
                mtype = entry.get('type')
                if mtype == 'image':
                    _add('blogger_media', None, entry.get('url'), entry.get('alt') or '')
                elif mtype == 'gif':
                    _add('blogger_media', None, entry.get('preview_url') or entry.get('url'), entry.get('alt') or '')
                elif mtype in ('youtube', 'video') and entry.get('preview_url'):
                    _add('blogger_media', None, entry.get('preview_url'), entry.get('alt') or '')

    # 1c. Telegram album media (item.tg.media — B3)
    tg = item.get('tg') if isinstance(item.get('tg'), dict) else None
    if tg is not None:
        tg_media = tg.get('media')
        if isinstance(tg_media, list):
            for entry in tg_media:
                if not isinstance(entry, dict):
                    continue
                mtype = entry.get('type')
                if mtype == 'image':
                    _add('blogger_media', None, entry.get('url'), entry.get('alt') or '')
                elif mtype == 'video' and entry.get('preview_url'):
                    _add('blogger_media', None, entry.get('preview_url'), entry.get('alt') or '')

    # 2. Cover image (deduplicated against body/blogger/tg media by exact URL/path)
    cover = item.get('image')
    if isinstance(cover, dict) and cover.get('url'):
        _add('cover', None, cover.get('url'), '')
    elif isinstance(cover, str) and cover.strip():
        _add('cover', None, cover, '')

    # 3. Quote media (deduplicated)
    if blogger is not None and isinstance(blogger.get('quote'), dict):
        q_media = blogger['quote'].get('media')
        if isinstance(q_media, list):
            for entry in q_media:
                if not isinstance(entry, dict):
                    continue
                mtype = entry.get('type')
                if mtype == 'image':
                    _add('quote_media', None, entry.get('url'), entry.get('alt') or '')
                elif mtype in ('youtube', 'video') and entry.get('preview_url'):
                    _add('quote_media', None, entry.get('preview_url'), entry.get('alt') or '')

    return candidates


def _capture_media(
    handle: _RebangTreeHandle,
    candidates: list[tuple[str, int | None, str, str]],
    *,
    max_total_bytes: int,
    now_iso: str,
) -> tuple[tuple[CapturedMediaRef, ...], tuple[CapturedMediaBlob, ...]]:
    del now_iso
    refs: list[CapturedMediaRef] = []
    blobs_by_sha: dict[str, CapturedMediaBlob] = {}
    used_bytes = 0

    for ord_idx, (role, block_index, raw_src, caption) in enumerate(candidates):
        if raw_src.startswith(('http://', 'https://')):
            safe_url = sanitize_http_url(raw_src)
            if safe_url:
                refs.append(CapturedMediaRef(
                    ord=ord_idx,
                    role=role,
                    block_index=block_index,
                    blob_sha256=None,
                    caption=caption,
                    orig_safe_url=safe_url,
                    status='remote_not_fetched',
                ))
            else:
                refs.append(CapturedMediaRef(
                    ord=ord_idx,
                    role=role,
                    block_index=block_index,
                    blob_sha256=None,
                    caption=caption,
                    orig_safe_url='',
                    status='invalid_format',
                ))
            continue

        segs = validate_media_rel(raw_src)
        if segs is None:
            refs.append(CapturedMediaRef(
                ord=ord_idx,
                role=role,
                block_index=block_index,
                blob_sha256=None,
                caption=caption,
                orig_safe_url='',
                status='invalid_format',
            ))
            continue

        try:
            raw_bytes = handle.read_file_segments(segs, max_bytes=MAX_SINGLE_IMAGE_BYTES)
        except OverflowError:
            refs.append(CapturedMediaRef(
                ord=ord_idx,
                role=role,
                block_index=block_index,
                blob_sha256=None,
                caption=caption,
                orig_safe_url='',
                status='over_limit',
            ))
            continue
        except ValueError:
            refs.append(CapturedMediaRef(
                ord=ord_idx,
                role=role,
                block_index=block_index,
                blob_sha256=None,
                caption=caption,
                orig_safe_url='',
                status='invalid_format',
            ))
            continue

        if raw_bytes is None:
            # B2: verify tree & media/ dir are present and stable before marking missing_in_site
            if not handle.verify_tree_intact(
                require_media_dir=True,
                extra_parent_dirs=segs[:-1],
                settle=True,
            ):
                raise _TransientTreeError('site tree removed, half-deleted, or unstable during media capture')
            refs.append(CapturedMediaRef(
                ord=ord_idx,
                role=role,
                block_index=block_index,
                blob_sha256=None,
                caption=caption,
                orig_safe_url='',
                status='missing_in_site',
            ))
            continue

        parsed = parse_image_header(raw_bytes)
        if parsed is None:
            refs.append(CapturedMediaRef(
                ord=ord_idx,
                role=role,
                block_index=block_index,
                blob_sha256=None,
                caption=caption,
                orig_safe_url='',
                status='invalid_format',
            ))
            continue

        mime, width, height = parsed
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        byte_size = len(raw_bytes)
        if sha256 not in blobs_by_sha:
            if used_bytes + byte_size > max_total_bytes:
                refs.append(CapturedMediaRef(
                    ord=ord_idx,
                    role=role,
                    block_index=block_index,
                    blob_sha256=None,
                    caption=caption,
                    orig_safe_url='',
                    status='over_limit',
                ))
                continue
            blobs_by_sha[sha256] = CapturedMediaBlob(
                sha256=sha256,
                mime=mime,
                byte_size=byte_size,
                width=width,
                height=height,
                data=raw_bytes,
            )
            used_bytes += byte_size

        refs.append(CapturedMediaRef(
            ord=ord_idx,
            role=role,
            block_index=block_index,
            blob_sha256=sha256,
            caption=caption,
            orig_safe_url='',
            status='saved',
        ))

    return tuple(refs), tuple(blobs_by_sha.values())


def _sanitize_blocks(blocks: object, media_by_block_idx: dict[int, CapturedMediaRef]) -> list[dict[str, object]]:
    if not isinstance(blocks, list):
        return []
    out: list[dict[str, object]] = []
    for idx, blk in enumerate(blocks):
        if not isinstance(blk, dict):
            continue
        btype = blk.get('type')
        if btype in ('p', 'h', 'quote', 'pre'):
            text = blk.get('text')
            if isinstance(text, str):
                out.append({'type': btype, 'text': text})
        elif btype in ('ul', 'ol'):
            raw_items = blk.get('items')
            if isinstance(raw_items, list):
                items = [it for it in raw_items if isinstance(it, str)]
                out.append({'type': btype, 'items': items})
        elif btype == 'hr':
            out.append({'type': 'hr'})
        elif btype == 'img':
            mref = media_by_block_idx.get(idx)
            img_block: dict[str, object] = {
                'type': 'img',
                'alt': blk.get('alt') if isinstance(blk.get('alt'), str) else '',
            }
            if mref is not None:
                img_block['media_ord'] = mref.ord
                img_block['status'] = mref.status
                if mref.blob_sha256:
                    img_block['blob_sha256'] = mref.blob_sha256
                if mref.orig_safe_url:
                    img_block['orig_safe_url'] = mref.orig_safe_url
            out.append(img_block)
    return out


def _has_text_blocks(blocks: list[dict[str, object]]) -> bool:
    for blk in blocks:
        btype = blk.get('type')
        if btype in ('p', 'h', 'quote', 'pre') and str(blk.get('text') or '').strip():
            return True
        if btype in ('ul', 'ol') and any(str(it).strip() for it in (blk.get('items') or [])):
            return True
    return False


def _sanitize_translation(item: dict[str, object]) -> dict[str, object] | None:
    if not item.get('translated'):
        return None
    tr = item.get('translation')
    if not isinstance(tr, dict):
        return None
    res: dict[str, object] = {
        'title': _str_field(tr, 'title', max_len=1024),
        'summary': _str_field(tr, 'summary', max_len=4096),
        'label': _str_field(tr, 'label', max_len=64),
        'engine': _str_field(tr, 'engine', max_len=64),
    }
    if tr.get('body_pending') is True:
        res['body_pending'] = True
    return res


def _sanitize_quote(item: dict[str, object]) -> dict[str, object] | None:
    q = item.get('quote')
    if isinstance(q, dict) and isinstance(q.get('text'), str) and q['text'].strip():
        return {
            'kind': _str_field(q, 'kind', max_len=32),
            'source_name': _str_field(q, 'source_name', max_len=256),
            'url': sanitize_http_url(q.get('url')),
            'text': q['text'],
        }
    blogger = item.get('blogger') if isinstance(item.get('blogger'), dict) else None
    if blogger and isinstance(blogger.get('quote'), dict):
        bq = blogger['quote']
        q_text = bq.get('text') if isinstance(bq.get('text'), str) else ''
        if q_text.strip() or bq.get('media'):
            return {
                'handle': _str_field(bq, 'handle', max_len=128),
                'display_name': _str_field(bq, 'display_name', max_len=256),
                'published_at': _str_field(bq, 'published_at', max_len=64),
                'url': sanitize_http_url(bq.get('url')),
                'text': q_text,
            }
    return None


def _build_snapshot_from_item(
    handle: _RebangTreeHandle,
    item: dict[str, object],
    meta: dict[str, object],
    *,
    capture_source: str,
    max_media_total_bytes: int,
    now_iso: str,
) -> CapturedSnapshot:
    item_id = str(item['id'])
    kind = str(item.get('kind') or 'news')
    item_type = 'post' if kind == 'post' else 'news'
    canonical_url = sanitize_http_url(item.get('url'))

    blogger = item.get('blogger') if isinstance(item.get('blogger'), dict) else None
    platform = _str_field(blogger, 'platform', max_len=64) if blogger else ''
    author_name = _str_field(blogger, 'display_name', max_len=256) if blogger else ''
    author_handle = _str_field(blogger, 'handle', max_len=128) if blogger else ''

    title = _str_field(item, 'title', max_len=1024)
    summary = _str_field(item, 'summary', max_len=8192)
    body = item.get('body') if isinstance(item.get('body'), str) else ''
    source_id = _str_field(item, 'source_id', max_len=128)
    source_name = _str_field(item, 'source_name', max_len=256)
    published_at = _str_field(item, 'published_at', max_len=64)
    time_kind = _str_field(item, 'time_kind', max_len=32)
    channel = _str_field(item, 'channel', max_len=64)
    lang = _str_field(item, 'lang', max_len=32)
    translated = bool(item.get('translated'))
    preview_policy = _str_field(item, 'preview_policy', max_len=64)
    translation = _sanitize_translation(item)
    quote = _sanitize_quote(item)

    web_body_pending = (
        item.get('web_body_pending') is True
        or (isinstance(item.get('translation'), dict) and item['translation'].get('body_pending') is True)
    )

    # Detect YouTube embed URLs safely
    embeds: list[dict[str, str]] = []
    has_youtube_media = False
    if blogger and isinstance(blogger.get('media'), list):
        for entry in blogger['media']:
            if isinstance(entry, dict) and entry.get('type') == 'youtube':
                has_youtube_media = True
                embed_url = _sanitize_embed_url(entry.get('url'))
                if embed_url:
                    embeds.append({'type': 'youtube', 'url': embed_url})

    is_youtube = platform == 'youtube' or has_youtube_media
    is_preview_policy = bool(preview_policy)

    # Capture media (always zero network, pure header check, K2 byte cap)
    candidates = _collect_media_candidates(item)
    media_refs, blobs = _capture_media(
        handle,
        candidates,
        max_total_bytes=max_media_total_bytes,
        now_iso=now_iso,
    )
    media_total_count = len(media_refs)
    media_saved_count = sum(1 for r in media_refs if r.status == 'saved')
    media_by_block_idx = {r.block_index: r for r in media_refs if r.role == 'block' and r.block_index is not None}

    # Determine completeness with strict policy guards
    orig_doc: dict[str, object] | None = None
    orig_status = 'not_applicable'

    if web_body_pending:
        completeness = 'body_pending'
        body = ''
        clean_blocks: list[dict[str, object]] = []
    elif is_preview_policy or is_youtube:
        body = ''
        clean_blocks = []
        has_preview_content = bool(summary.strip() or embeds or media_total_count > 0 or title.strip())
        completeness = 'preview_only' if has_preview_content else 'link_only'
    else:
        clean_blocks = _sanitize_blocks(item.get('blocks'), media_by_block_idx)
        has_body_text = bool(body.strip()) or _has_text_blocks(clean_blocks)
        has_quote_text = bool(quote and str(quote.get('text') or '').strip())
        has_any_text = bool(title.strip() or summary.strip() or has_body_text or has_quote_text)

        if not has_any_text and media_total_count > 0 and media_saved_count == 0:
            completeness = 'media_only_missing'
        elif platform == 'blog' and not has_body_text:
            completeness = 'preview_only' if summary.strip() else 'link_only'
        elif has_body_text or (item_type == 'post' and (summary.strip() or has_quote_text or media_saved_count > 0)):
            completeness = 'full_body'
        elif summary.strip():
            completeness = 'preview_only'
        else:
            completeness = 'link_only'

        # Load verified orig/<32hex>.json ONLY when not restricted to preview/link/pending
        raw_orig_ref = item.get('orig_ref')
        if completeness in ('full_body', 'media_only_missing') and isinstance(raw_orig_ref, str) and raw_orig_ref:
            orig_doc = _load_verified_orig(handle, item_id, raw_orig_ref)
            orig_status = 'saved' if orig_doc is not None else 'missing'

    payload: dict[str, object] = {
        'schema': 'rebang.fav-snapshot/1',
        'item_type': item_type,
        'item_id': item_id,
        'canonical_url': canonical_url,
        'channel': channel,
        'title': title,
        'summary': summary,
        'body': body,
        'blocks': clean_blocks,
        'lang': lang,
        'translated': translated,
    }
    if preview_policy:
        payload['preview_policy'] = preview_policy
    if translation is not None:
        payload['translation'] = translation
    if orig_doc is not None:
        payload['orig'] = orig_doc
    if quote is not None:
        payload['quote'] = quote
    if blogger is not None:
        blogger_info: dict[str, object] = {
            'platform': platform,
            'handle': author_handle,
            'display_name': author_name,
        }
        if embeds:
            blogger_info['embeds'] = embeds
        payload['blogger'] = blogger_info

    pub_id = meta.get('publication_id') if isinstance(meta.get('publication_id'), str) else None
    blogger_rev = meta.get('blogger_revision') if isinstance(meta.get('blogger_revision'), str) else None

    return CapturedSnapshot(
        item_type=item_type,
        item_id=item_id,
        canonical_url=canonical_url,
        capture_source=capture_source,
        completeness=completeness,
        orig_status=orig_status,
        media_saved_count=media_saved_count,
        media_total_count=media_total_count,
        publication_id=pub_id,
        blogger_revision=blogger_rev,
        title=title or summary[:160],
        source_id=source_id,
        source_name=source_name,
        platform=platform,
        author_name=author_name,
        author_handle=author_handle,
        published_at=published_at,
        time_kind=time_kind,
        payload=payload,
        media_refs=media_refs,
        blobs=blobs,
    )


class SiteReader:
    """Safe, read-only reader for site_live and site_prev static rebang/ trees."""

    def __init__(self, config: FavConfig) -> None:
        self.config = config

    def _trees(self) -> list[tuple[str, Path]]:
        trees: list[tuple[str, Path]] = [('site_live', Path(self.config.site_root))]
        if self.config.site_prev_root is not None:
            trees.append(('site_prev', Path(self.config.site_prev_root)))
        return trees

    def read_item(self, item_id: str, *, now_iso: str) -> CapturedSnapshot | None:
        """Locate and capture a news/post item from site_live, falling back to site_prev."""
        if not isinstance(item_id, str) or not item_id or len(item_id) > 256:
            return None
        for source_label, tree_root in self._trees():
            snap = self._read_item_from_tree_with_retry(tree_root, source_label, item_id, now_iso=now_iso)
            if snap is not None:
                return snap
        return None

    def read_hot_item(
        self,
        item_id: str,
        canonical_url: str,
        *,
        hot_date: str | None = None,
        now_iso: str,
    ) -> CapturedSnapshot | None:
        """Locate and capture a current or past-day hotsearch item from site_live / site_prev."""
        clean_url = sanitize_http_url(canonical_url)
        if not clean_url:
            return None
        if hot_date is not None and not _HOT_DATE_RE.fullmatch(hot_date):
            return None
        for source_label, tree_root in self._trees():
            snap = self._read_hot_from_tree_with_retry(
                tree_root, source_label, item_id, clean_url, hot_date=hot_date, now_iso=now_iso
            )
            if snap is not None:
                return snap
        return None

    def _read_item_from_tree_with_retry(
        self, tree_root: Path, source_label: str, item_id: str, *, now_iso: str
    ) -> CapturedSnapshot | None:
        for attempt in range(2):
            try:
                return self._read_item_once(tree_root, source_label, item_id, now_iso=now_iso)
            except _TransientTreeError:
                if attempt == 0:
                    continue
                return None
            except (OSError, ValueError, OverflowError, UnicodeDecodeError, json.JSONDecodeError):
                return None
        return None

    def _read_item_once(
        self, tree_root: Path, source_label: str, item_id: str, *, now_iso: str
    ) -> CapturedSnapshot | None:
        try:
            handle_ctx = _RebangTreeHandle(tree_root, settle_seconds=self.config.tree_enoent_settle_seconds)
        except OSError:
            return None
        try:
            with handle_ctx as handle:
                meta_loaded = handle.read_json_segments(('data', 'meta.json'))
                if meta_loaded is None:
                    return None
                _, meta = meta_loaded
                if not isinstance(meta, dict) or meta.get('schema') != 'rebang.site-meta/1':
                    return None

                idx_loaded = handle.read_json_segments(('data', 'id-index.json'))
                if idx_loaded is None:
                    if not handle.verify_tree_intact():
                        raise _TransientTreeError('site tree mutated before id-index read')
                    return None
                _, id_index = idx_loaded
                if not isinstance(id_index, dict):
                    return None

                target = id_index.get(item_id)
                validated = _validate_target_path(target)
                if validated is None:
                    return None
                target_kind, target_segs = validated

                if target_kind == 'meta':
                    found = _find_item_in_meta_banners(meta, item_id)
                else:
                    page_loaded = handle.read_json_segments(target_segs)
                    if page_loaded is None:
                        if not handle.verify_tree_intact():
                            raise _TransientTreeError('site tree mutated before page read')
                        return None
                    _, page = page_loaded
                    if not isinstance(page, dict):
                        return None
                    if target_kind == 'channel':
                        pub_id = meta.get('publication_id')
                        if not pub_id or page.get('publication_id') != pub_id:
                            return None
                    elif target_kind == 'blogger':
                        built_at = meta.get('built_at')
                        blogger_rev = meta.get('blogger_revision')
                        if not built_at or not blogger_rev:
                            return None
                        if page.get('built_at') != built_at or page.get('blogger_revision') != blogger_rev:
                            return None
                    found = None
                    for row in page.get('items') or ():
                        if isinstance(row, dict) and row.get('id') == item_id:
                            found = row
                            break

                if found is None:
                    if not handle.verify_tree_intact():
                        raise _TransientTreeError('site tree mutated before item resolution')
                    return None
                snap = _build_snapshot_from_item(
                    handle,
                    found,
                    meta,
                    capture_source=source_label,
                    max_media_total_bytes=self.config.max_media_total_bytes,
                    now_iso=now_iso,
                )
                has_local_media = any(r.status != 'remote_not_fetched' for r in snap.media_refs)
                has_orig_ref = bool(isinstance(found.get('orig_ref'), str) and found.get('orig_ref'))
                # B2: final integrity check ensures tree & critical dirs remained intact through capture
                if not handle.verify_tree_intact(
                    require_media_dir=has_local_media,
                    require_orig_dir=has_orig_ref,
                ):
                    raise _TransientTreeError('site tree mutated during snapshot capture')
                return snap
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ESTALE):
                raise _TransientTreeError(str(exc)) from None
            return None

    def _read_hot_from_tree_with_retry(
        self,
        tree_root: Path,
        source_label: str,
        item_id: str,
        canonical_url: str,
        *,
        hot_date: str | None,
        now_iso: str,
    ) -> CapturedSnapshot | None:
        for attempt in range(2):
            try:
                return self._read_hot_once(
                    tree_root, source_label, item_id, canonical_url, hot_date=hot_date, now_iso=now_iso
                )
            except _TransientTreeError:
                if attempt == 0:
                    continue
                return None
            except (OSError, ValueError, OverflowError, UnicodeDecodeError, json.JSONDecodeError):
                return None
        return None

    def _read_hot_once(
        self,
        tree_root: Path,
        source_label: str,
        item_id: str,
        canonical_url: str,
        *,
        hot_date: str | None,
        now_iso: str,
    ) -> CapturedSnapshot | None:
        del now_iso
        try:
            with _RebangTreeHandle(tree_root, settle_seconds=self.config.tree_enoent_settle_seconds) as handle:
                meta_loaded = handle.read_json_segments(('data', 'meta.json'))
                if meta_loaded is None:
                    return None
                _, meta = meta_loaded
                if not isinstance(meta, dict) or meta.get('schema') != 'rebang.site-meta/1':
                    return None

                if hot_date:
                    hot_segs: tuple[str, ...] = ('data', 'hotsearch', f'{hot_date}.json')
                else:
                    hot_segs = ('data', 'hotsearch.json')

                hot_loaded = handle.read_json_segments(hot_segs)
                if hot_loaded is None:
                    return None
                _, hot_doc = hot_loaded
                if not isinstance(hot_doc, dict) or hot_doc.get('schema') != 'rebang.hotsearch/1':
                    return None

                pub_id = meta.get('publication_id') if isinstance(meta.get('publication_id'), str) else None
                if not hot_date:
                    if not pub_id or hot_doc.get('publication_id') != pub_id:
                        return None
                else:
                    if hot_doc.get('date') != hot_date:
                        return None

                providers = hot_doc.get('providers')
                if not isinstance(providers, list):
                    return None

                matched_provider: dict[str, object] | None = None
                matched_entry: dict[str, object] | None = None
                for provider in providers:
                    if not isinstance(provider, dict):
                        continue
                    pid = str(provider.get('id') or '')
                    for entry in provider.get('items') or ():
                        if not isinstance(entry, dict):
                            continue
                        entry_url = sanitize_http_url(entry.get('url'))
                        if not entry_url or entry_url != canonical_url:
                            continue
                        rank = entry.get('rank')
                        # Accept either matching canonical_url with hot-<hash> or hot:<provider>:<rank> or custom hot id
                        if item_id in (f'hot:{pid}:{rank}', _hot_id_js(entry_url)) or item_id.startswith('hot'):
                            matched_provider = provider
                            matched_entry = entry
                            break
                    if matched_entry is not None:
                        break

                if matched_entry is None or matched_provider is None:
                    return None

                pid = _str_field(matched_provider, 'id', max_len=64)
                pname = _str_field(matched_provider, 'name', max_len=128) or pid
                title = _str_field(matched_entry, 'title', max_len=1024)
                hot_metric = _str_field(matched_entry, 'hot', max_len=128)
                rank = matched_entry.get('rank') if isinstance(matched_entry.get('rank'), int) else None
                generated_at = _str_field(hot_doc, 'generated_at', max_len=64)
                resolved_date = hot_date or _str_field(hot_doc, 'date', max_len=32) or _str_field(meta, 'today', max_len=32)

                payload: dict[str, object] = {
                    'schema': 'rebang.fav-snapshot/1',
                    'item_type': 'hot',
                    'item_id': item_id,
                    'canonical_url': canonical_url,
                    'title': title,
                    'summary': '',
                    'body': '',
                    'blocks': [],
                    'hot': {
                        'provider_id': pid,
                        'provider_name': pname,
                        'rank': rank,
                        'hot_metric': hot_metric,
                        'hot_date': resolved_date,
                        'generated_at': generated_at,
                    },
                }

                if not handle.verify_tree_intact():
                    raise _TransientTreeError('site tree mutated during hotsearch capture')

                return CapturedSnapshot(
                    item_type='hot',
                    item_id=item_id,
                    canonical_url=canonical_url,
                    capture_source=source_label,
                    completeness='link_only',
                    orig_status='not_applicable',
                    media_saved_count=0,
                    media_total_count=0,
                    publication_id=pub_id if not hot_date else None,
                    blogger_revision=None,
                    title=title,
                    source_id=f'hotsearch:{pid}' if pid else 'hotsearch',
                    source_name=pname,
                    platform='hotsearch',
                    author_name='',
                    author_handle='',
                    published_at=generated_at,
                    time_kind='fetched',
                    payload=payload,
                    media_refs=(),
                    blobs=(),
                )
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ESTALE):
                raise _TransientTreeError(str(exc)) from None
            return None
