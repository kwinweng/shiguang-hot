"""Pure Python 3.10 stdlib image header validation and URL/path sanitization (M13).

No external imaging library and no pixel decoding: parses only magic bytes and
header dimensions for PNG, JPEG, GIF, and WebP (VP8 / VP8L / VP8X).
"""
from __future__ import annotations

import re
import struct
from urllib.parse import urlsplit

from .config import MAX_IMAGE_PIXELS, MAX_IMAGE_SIDE, MAX_SINGLE_IMAGE_BYTES

_JPEG_SOF_MARKERS = frozenset((
    0xC0, 0xC1, 0xC2, 0xC3,
    0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB,
    0xCD, 0xCE, 0xCF,
))

MIME_TO_EXT = {
    'image/jpeg': 'jpg',
    'image/png': 'png',
    'image/webp': 'webp',
    'image/gif': 'gif',
}

_SAFE_SEGMENT_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
_UNSAFE_URL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f\\<>"`]')


def parse_image_header(data: bytes) -> tuple[str, int, int] | None:
    """Parse image magic bytes and dimensions without decoding pixels.

    Returns ``(mime, width, height)`` when valid and within configured bounds,
    otherwise ``None``. Rejects HTML, SVG, XML, truncated headers, oversized
    files, and dimension/pixel bombs.
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12:
        return None
    if len(data) > MAX_SINGLE_IMAGE_BYTES:
        return None

    mime = ''
    width = 0
    height = 0

    # PNG: 8-byte signature + IHDR chunk
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        if len(data) < 24 or data[12:16] != b'IHDR':
            return None
        width, height = struct.unpack('>II', data[16:24])
        mime = 'image/png'

    # GIF87a / GIF89a
    elif data[:6] in (b'GIF87a', b'GIF89a'):
        width, height = struct.unpack('<HH', data[6:10])
        mime = 'image/gif'

    # JPEG: walk markers to SOF
    elif data[:2] == b'\xff\xd8':
        pos = 2
        n = len(data)
        while pos + 4 <= n:
            if data[pos] != 0xFF:
                return None
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                return None
            marker = data[pos]
            pos += 1
            if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7) or marker == 0x01:
                continue
            if marker == 0xDA:  # Start of Scan reached before any SOF
                return None
            if pos + 2 > n:
                return None
            seg_len = struct.unpack('>H', data[pos:pos + 2])[0]
            if seg_len < 2 or pos + seg_len > n:
                return None
            if marker in _JPEG_SOF_MARKERS:
                if seg_len < 7:
                    return None
                height, width = struct.unpack('>HH', data[pos + 3:pos + 7])
                mime = 'image/jpeg'
                break
            pos += seg_len
        if not mime:
            return None

    # WebP: RIFF....WEBP + VP8 / VP8L / VP8X
    elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        if len(data) < 20:
            return None
        chunk_id = data[12:16]
        if chunk_id == b'VP8 ':
            if len(data) < 30 or data[23:26] != b'\x9d\x01\x2a':
                return None
            raw_w, raw_h = struct.unpack('<HH', data[26:30])
            width = raw_w & 0x3FFF
            height = raw_h & 0x3FFF
            mime = 'image/webp'
        elif chunk_id == b'VP8L':
            if len(data) < 25 or data[20] != 0x2F:
                return None
            bits = struct.unpack('<I', data[21:25])[0]
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            mime = 'image/webp'
        elif chunk_id == b'VP8X':
            if len(data) < 30:
                return None
            width = int.from_bytes(data[24:27], 'little') + 1
            height = int.from_bytes(data[27:30], 'little') + 1
            mime = 'image/webp'
        else:
            return None
    else:
        return None

    if width <= 0 or height <= 0:
        return None
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE:
        return None
    if width * height > MAX_IMAGE_PIXELS:
        return None
    return (mime, width, height)


def sanitize_http_url(value: object, *, max_len: int = 2048) -> str:
    """Return a clean http(s) URL or empty string if unsafe/invalid.

    Rejects javascript:, data:, vbscript:, control chars, whitespace,
    backslashes, userinfo credentials, and port 0.
    """
    if not isinstance(value, str):
        return ''
    trimmed = value.strip()
    if not trimmed or len(trimmed) > max_len:
        return ''
    if _UNSAFE_URL_CHARS_RE.search(trimmed) or any(ch.isspace() for ch in trimmed):
        return ''
    try:
        parsed = urlsplit(trimmed)
    except ValueError:
        return ''
    scheme = parsed.scheme.lower()
    if scheme not in ('http', 'https'):
        return ''
    if not parsed.hostname:
        return ''
    if parsed.username is not None or parsed.password is not None:
        return ''
    try:
        port = parsed.port
    except ValueError:
        return ''
    if port == 0:
        return ''
    return trimmed


def validate_media_rel(rel: object) -> tuple[str, ...] | None:
    """Validate a site-local relative media path (``media/<safe_rel>``).

    Returns a tuple of safe path segments starting with ``'media'`` or ``None``.
    """
    if not isinstance(rel, str):
        return None
    cleaned = rel.strip()
    if not cleaned or len(cleaned) > 512:
        return None
    if cleaned.startswith('/') or '\\' in cleaned or '\x00' in cleaned:
        return None
    parts = cleaned.split('/')
    if len(parts) < 2 or len(parts) > 8 or parts[0] != 'media':
        return None
    for seg in parts[1:]:
        if seg in ('.', '..') or not _SAFE_SEGMENT_RE.fullmatch(seg):
            return None
    return tuple(parts)


def extension_for_mime(mime: str) -> str:
    return MIME_TO_EXT.get(mime, 'bin')
