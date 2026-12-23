"""PR-0 contract, synthetic fixture, pure-stdlib image header, and static XSS gate tests (item:925)."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from rebang.contract import schema
from tools import lint_repo_rules as linter

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_DOC = ROOT / 'docs' / 'fav-contract.md'
DECISIONS_DOC = ROOT / 'DECISIONS.md'
NOT_DOING_DOC = ROOT / 'NOT-DOING.md'
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'fav_synthetic'

FORBIDDEN_LOCAL_PATH_PATTERNS = (
    '/Users/',
    '/Volumes/',
    'chat-scratch',
    'agy-sessions',
)
ALLOWED_SYNTHETIC_HOSTS = frozenset(('example.test', 'www.youtube-nocookie.com'))

MAX_IMAGE_SIDE = 8192
MAX_IMAGE_PIXELS = 25_000_000
_JPEG_SOF_MARKERS = frozenset((
    0xC0, 0xC1, 0xC2, 0xC3,
    0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB,
    0xCD, 0xCE, 0xCF,
))


def parse_image_header_stdlib(data: bytes) -> tuple[str, int, int] | None:
    """Pure Python 3.10 stdlib image header parser (PNG, JPEG, GIF, WebP VP8/VP8L/VP8X).

    Returns (mime, width, height) when magic bytes and dimension bounds are valid, else None.
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12:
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


def _iter_urls(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ('url', 'orig_url', 'preview_url', 'avatar', 'src') and isinstance(v, str):
                yield v
            else:
                yield from _iter_urls(v)
    elif isinstance(obj, list):
        for entry in obj:
            yield from _iter_urls(entry)


def _count_text_slots(blocks: list[dict]) -> int:
    total = 0
    for blk in blocks:
        btype = blk.get('type')
        if btype in ('p', 'h', 'quote', 'pre'):
            total += 1
        elif btype in ('ul', 'ol'):
            total += len(blk.get('items') or [])
    return total


class FavContractDocAndGovernanceTests(unittest.TestCase):
    def test_contract_doc_locks_all_measured_do_baselines_and_links(self):
        self.assertTrue(CONTRACT_DOC.is_file(), 'docs/fav-contract.md must exist')
        text = CONTRACT_DOC.read_text(encoding='utf-8')
        for forbidden in FORBIDDEN_LOCAL_PATH_PATTERNS:
            self.assertNotIn(forbidden, text, f'docs/fav-contract.md must not leak {forbidden!r}')
        for target in linter.MARKDOWN_LINK_RE.findall(text):
            if '://' in target or target.startswith(('mailto:', '/')):
                continue
            resolved = (CONTRACT_DOC.parent / target).resolve()
            self.assertTrue(resolved.exists(), f'broken relative link in docs/fav-contract.md: {target}')

        required_terms = (
            'item:925',
            'e14402',
            'Ubuntu 22.04.5 LTS',
            'Python 3.10.12',
            'SQLite 3.37.2',
            'journal_mode=DELETE',
            'synchronous=FULL',
            '8.08 GiB',
            '451 MiB',
            '2.5 GiB',
            '512 MiB',
            '5.0 GiB',
            '+3.08 GiB',
            '/var/www/news.kwinweng.com/rebang/',
            '/usr/local/libexec/news-sync.sh',
            '.news-sync-previous',
            '20 分钟',
            'nginx/1.18.0',
            'www-data',
            'SupplementaryGroups=www-data',
            '0660',
            'location ^~ /api/fav/',
            'location ^~ /api/ { return 404; }',
            '/usr/bin/rrsync',
            '1.0.0-1ubuntu0.1',
            '50–52 GiB',
            '0600',
            'PR-0 → L1 → L3 → L2',
        )
        for term in required_terms:
            self.assertIn(term, text, f'docs/fav-contract.md missing locked baseline term {term!r}')

    def test_decisions_and_not_doing_register_single_exception(self):
        decisions = DECISIONS_DOC.read_text(encoding='utf-8')
        not_doing = NOT_DOING_DOC.read_text(encoding='utf-8')
        for doc_name, text in (('DECISIONS.md', decisions), ('NOT-DOING.md', not_doing)):
            for needle in ('item:925', 'e14402', '批准破例立项', '/api/fav/v1', 'docs/fav-contract.md', '单一例外'):
                self.assertIn(needle, text, f'{doc_name} missing single-exception record {needle!r}')

    def test_contract_sql_ddl_executes_and_enforces_invariants(self):
        text = CONTRACT_DOC.read_text(encoding='utf-8')
        match = re.search(r'```sql\n(.*?)```', text, re.DOTALL)
        self.assertIsNotNone(match, 'docs/fav-contract.md must include SQLite DDL block')
        ddl = match.group(1)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'contract_check.sqlite3'
            conn = sqlite3.connect(db_path)
            try:
                mode = conn.execute('PRAGMA journal_mode=DELETE;').fetchone()[0]
                self.assertEqual(mode.lower(), 'delete')
                conn.execute('PRAGMA synchronous=FULL;')
                conn.execute('PRAGMA foreign_keys=ON;')
                conn.executescript(ddl)

                # Non-hot item_id must be globally unique across news/post/legacy
                conn.execute(
                    "INSERT INTO favorites (favorite_id, item_type, item_id, canonical_url, state, rev, saved_at, saved_at_kind, updated_at) "
                    "VALUES ('fav_000000000000000000000001', 'news', 'mit-news-ai:s1', '', 'active', 1, '2026-12-23T14:00:00+08:00', 'exact', '2026-12-23T14:00:00+08:00')"
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO favorites (favorite_id, item_type, item_id, canonical_url, state, rev, saved_at, saved_at_kind, updated_at) "
                        "VALUES ('fav_000000000000000000000002', 'legacy', 'mit-news-ai:s1', '', 'active', 1, NULL, 'imported', '2026-12-23T14:01:00+08:00')"
                    )

                # Hot item requires non-empty canonical_url
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO favorites (favorite_id, item_type, item_id, canonical_url, state, rev, saved_at, saved_at_kind, updated_at) "
                        "VALUES ('fav_000000000000000000000003', 'hot', 'hot:baidu:1', '', 'active', 1, '2026-12-23T14:00:00+08:00', 'exact', '2026-12-23T14:00:00+08:00')"
                    )

                # Multiple snapshots allowed for refill (seq 1 non-current, seq 2 current), but at most one is_current=1
                conn.execute(
                    "INSERT INTO snapshots (snapshot_id, favorite_id, snapshot_seq, is_current, capture_source, completeness, orig_status, captured_at, payload_json) "
                    "VALUES ('snap_1', 'fav_000000000000000000000001', 1, 0, 'site_prev', 'body_pending', 'missing', '2026-12-23T13:45:00+08:00', '{}')"
                )
                conn.execute(
                    "INSERT INTO snapshots (snapshot_id, favorite_id, snapshot_seq, is_current, capture_source, completeness, orig_status, captured_at, payload_json) "
                    "VALUES ('snap_2', 'fav_000000000000000000000001', 2, 1, 'site_live', 'full_body', 'saved', '2026-12-23T14:05:00+08:00', '{}')"
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO snapshots (snapshot_id, favorite_id, snapshot_seq, is_current, capture_source, completeness, orig_status, captured_at, payload_json) "
                        "VALUES ('snap_3', 'fav_000000000000000000000001', 3, 1, 'site_live', 'full_body', 'saved', '2026-12-23T14:10:00+08:00', '{}')"
                    )
            finally:
                conn.close()


class FavSyntheticFixturesTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((FIXTURE_DIR / 'manifest.json').read_text(encoding='utf-8'))
        self.live = FIXTURE_DIR / self.manifest['trees']['site_live']
        self.prev = FIXTURE_DIR / self.manifest['trees']['site_prev']

    def test_rebang_outer_directory_structure_and_sanitization(self):
        self.assertEqual(self.manifest['site_root_subdir'], 'rebang')
        self.assertEqual(self.live.name, 'rebang')
        self.assertEqual(self.prev.name, 'rebang')
        self.assertFalse((self.live.parent / 'data').exists(), 'data/ must live under site_live/rebang/, not site_live/')
        self.assertFalse((self.prev.parent / 'data').exists(), 'data/ must live under site_prev/rebang/, not site_prev/')

        for tree in (self.live, self.prev):
            self.assertTrue((tree / 'data' / 'meta.json').is_file())
            self.assertTrue((tree / 'data' / 'id-index.json').is_file())
            self.assertTrue((tree / 'media').is_dir())

        # Scan all JSON/TXT files for forbidden local paths, secrets, and non-synthetic external URLs
        for path in sorted(FIXTURE_DIR.rglob('*')):
            if not path.is_file() or path.suffix.lower() not in ('.json', '.txt'):
                continue
            raw = path.read_text(encoding='utf-8')
            for forbidden in FORBIDDEN_LOCAL_PATH_PATTERNS:
                self.assertNotIn(forbidden, raw, f'{path} leaked local path {forbidden!r}')
            for label, pattern in linter.SECRET_CONTENT_PATTERNS:
                self.assertIsNone(pattern.search(raw), f'{path} matched secret pattern {label}')
            if path.suffix.lower() == '.json':
                doc = json.loads(raw)
                for url in _iter_urls(doc):
                    if url.startswith(('http://', 'https://')):
                        host = (urlsplit(url).hostname or '').lower()
                        self.assertIn(host, ALLOWED_SYNTHETIC_HOSTS, f'{path} uses non-synthetic host {host!r}')

    def test_meta_id_index_and_revision_consistency_across_live_and_prev(self):
        for tree in (self.live, self.prev):
            meta = json.loads((tree / 'data' / 'meta.json').read_text(encoding='utf-8'))
            id_index = json.loads((tree / 'data' / 'id-index.json').read_text(encoding='utf-8'))
            self.assertEqual(meta['schema'], 'rebang.site-meta/1')
            self.assertNotIn('bloggers.json', set(id_index.values()))
            for item_id, rel in id_index.items():
                data_file = tree / 'data' / rel
                self.assertTrue(data_file.is_file(), f'missing data file {rel} referenced by id-index.json')
                payload = json.loads(data_file.read_text(encoding='utf-8'))
                ids_in_file = {row['id'] for row in payload.get('items') or []}
                self.assertIn(item_id, ids_in_file, f'{item_id} missing from {rel}')
                if rel.startswith('channel/'):
                    self.assertEqual(payload['publication_id'], meta['publication_id'])
                elif rel.startswith('blogger/'):
                    self.assertEqual(payload['built_at'], meta['built_at'])
                    self.assertEqual(payload['blogger_revision'], meta['blogger_revision'])

    def test_scenarios_s1_through_s7_and_prev_fallback(self):
        sc = self.manifest['scenarios']

        # S1: translated long article with 5 local images + compliant orig/<32hex>.json + merged.json
        s1_page = json.loads((self.live / sc['S1']['data_path']).read_text(encoding='utf-8'))
        s1 = next(it for it in s1_page['items'] if it['id'] == sc['S1']['item_id'])
        self.assertTrue(s1['translated'])
        self.assertGreater(len(sc['S1']['local_media']), 4, 'S1 should have >4 local images to cover K2 no-4-image-cap')
        for rel in sc['S1']['local_media']:
            parsed = parse_image_header_stdlib((self.live / rel).read_bytes())
            self.assertIsNotNone(parsed, f'S1 local media {rel} failed pure-stdlib header parsing')

        orig_ref = s1['orig_ref']
        self.assertEqual(orig_ref, sc['S1']['orig_ref'])
        self.assertRegex(orig_ref, r'^[0-9a-f]{32}$')
        orig_raw = (self.live / sc['S1']['orig_path']).read_text(encoding='utf-8')
        expected_ref = hashlib.sha256(f'{s1["id"]}\0{orig_raw}'.encode('utf-8')).hexdigest()[:32]
        self.assertEqual(orig_ref, expected_ref)
        orig_doc = json.loads(orig_raw)
        self.assertEqual(orig_doc['v'], 1)
        self.assertEqual(orig_doc['id'], s1['id'])
        self.assertEqual(len(orig_doc['texts']), _count_text_slots(s1['blocks']))
        self.assertNotIn('http://', orig_raw)
        self.assertNotIn('https://', orig_raw)
        self.assertNotIn('<', orig_raw)

        s1_merged = json.loads((self.live / sc['S1']['merged_data_path']).read_text(encoding='utf-8'))
        self.assertEqual(s1_merged['schema'], 'rebang.merged/1')
        self.assertTrue(any(it['id'] == sc['S1']['merged_item_id'] for it in s1_merged['items']))

        # S2: X post with external remote images (0 local site images) + orig
        s2_page = json.loads((self.live / sc['S2']['data_path']).read_text(encoding='utf-8'))
        s2 = next(it for it in s2_page['items'] if it['id'] == sc['S2']['item_id'])
        self.assertEqual(s2['blogger']['platform'], 'x')
        s2_media = s2['blogger']['media']
        self.assertEqual(len(s2_media), 2)
        self.assertTrue(all(m['url'].startswith('https://example.test/') for m in s2_media))
        self.assertTrue((self.live / sc['S2']['orig_path']).is_file())

        # S3: web_body_pending=True in live + pending-to-refilled pair across prev -> live
        s3_pending = next(it for it in s1_page['items'] if it['id'] == sc['S3']['item_id'])
        self.assertIs(s3_pending['web_body_pending'], True)
        self.assertEqual(s3_pending['body'], '')
        self.assertEqual(s3_pending['blocks'], [])

        prev_page = json.loads((self.prev / 'data/channel/tech-ai/page-1.json').read_text(encoding='utf-8'))
        s3_before = next(it for it in prev_page['items'] if it['id'] == sc['S3']['refill_item_id'])
        s3_after = next(it for it in s1_page['items'] if it['id'] == sc['S3']['refill_item_id'])
        self.assertIs(s3_before['web_body_pending'], True)
        self.assertNotIn('web_body_pending', s3_after)
        self.assertTrue(bool(s3_after['body']) and len(s3_after['blocks']) >= 2)
        self.assertEqual(s3_after['orig_ref'], sc['S3']['refill_orig_ref'])

        # S4: preview_policy blog post
        s4_page = json.loads((self.live / sc['S4']['data_path']).read_text(encoding='utf-8'))
        s4 = next(it for it in s4_page['items'] if it['id'] == sc['S4']['item_id'])
        self.assertEqual(s4['preview_policy'], 'feed_summary')
        self.assertEqual(s4['body'], '')
        self.assertEqual(s4['blocks'], [])
        self.assertNotIn('orig_ref', s4)

        # S5: current and past-day hotsearch
        hot_cur = json.loads((self.live / sc['S5']['current_path']).read_text(encoding='utf-8'))
        hot_past = json.loads((self.live / sc['S5']['past_archive_path']).read_text(encoding='utf-8'))
        hot_idx = json.loads((self.live / sc['S5']['index_path']).read_text(encoding='utf-8'))
        self.assertEqual(schema.check_hotsearch(hot_cur)[1], [])
        self.assertEqual(schema.check_hotsearch(hot_past)[1], [])
        self.assertEqual(hot_past['date'], sc['S5']['past_archive_date'])
        self.assertIn(sc['S5']['past_archive_date'], [d['date'] for d in hot_idx['dates']])
        self.assertNotEqual(
            hot_cur['providers'][0]['items'][0]['url'],
            hot_past['providers'][0]['items'][0]['url'],
        )

        # S6: YouTube post with youtube-nocookie embed and 0 local images
        s6_page = json.loads((self.live / sc['S6']['data_path']).read_text(encoding='utf-8'))
        s6 = next(it for it in s6_page['items'] if it['id'] == sc['S6']['item_id'])
        self.assertEqual(s6['blogger']['platform'], 'youtube')
        yt_media = s6['blogger']['media'][0]
        self.assertEqual(yt_media['type'], 'youtube')
        self.assertEqual(urlsplit(yt_media['url']).hostname, sc['S6']['expected_embed_host'])
        self.assertTrue(yt_media['preview_url'].startswith('https://example.test/'))

        # S7: media-only post referencing missing local media file + prev-only Telegram post
        s7_page = json.loads((self.live / sc['S7']['data_path']).read_text(encoding='utf-8'))
        s7 = next(it for it in s7_page['items'] if it['id'] == sc['S7']['item_id'])
        self.assertEqual(s7['title'], '')
        self.assertEqual(s7['summary'], '')
        self.assertEqual(s7['body'], '')
        self.assertEqual(s7['blogger']['media'][0]['url'], sc['S7']['missing_media_rel'])
        self.assertFalse((self.live / sc['S7']['missing_media_rel']).exists())

        live_idx = json.loads((self.live / 'data/id-index.json').read_text(encoding='utf-8'))
        prev_idx = json.loads((self.prev / 'data/id-index.json').read_text(encoding='utf-8'))
        prev_only_id = sc['S7']['prev_only_item_id']
        self.assertNotIn(prev_only_id, live_idx)
        self.assertIn(prev_only_id, prev_idx)
        self.assertIsNotNone(parse_image_header_stdlib((self.prev / sc['S7']['prev_only_media']).read_bytes()))

    def test_legacy_favorites_v1_import_samples(self):
        imp = self.manifest['imports']
        mixed = json.loads((FIXTURE_DIR / imp['mixed_v1']).read_text(encoding='utf-8'))
        self.assertEqual(mixed['version'], 1)
        items = mixed['items']
        self.assertTrue(any(set(row.keys()) == {'id'} for row in items), 'must include pure-ID entry')
        self.assertTrue(any(row.get('id') == 'bbc-world:off-shelf-card' for row in items), 'must include off-shelf card')
        self.assertTrue(any('id' not in row for row in items), 'must include invalid entry missing id')
        ids = [row['id'] for row in items if 'id' in row]
        self.assertGreater(len(ids), len(set(ids)), 'must include duplicate id for idempotency testing')

        arr = json.loads((FIXTURE_DIR / imp['array_v1']).read_text(encoding='utf-8'))
        self.assertIsInstance(arr, list)
        self.assertTrue(any(isinstance(x, str) for x in arr))

        with self.assertRaises(json.JSONDecodeError):
            json.loads((FIXTURE_DIR / imp['malformed']).read_text(encoding='utf-8'))


class PureStdlibImageHeaderTests(unittest.TestCase):
    def test_valid_synthetic_image_headers_parse_exact_dimensions(self):
        manifest = json.loads((FIXTURE_DIR / 'manifest.json').read_text(encoding='utf-8'))
        valid_entries = manifest['media_samples']['valid']
        self.assertEqual(len(valid_entries), 6)
        seen_mimes = set()
        for entry in valid_entries:
            raw = (FIXTURE_DIR / entry['file']).read_bytes()
            parsed = parse_image_header_stdlib(raw)
            self.assertEqual(
                parsed,
                (entry['mime'], entry['width'], entry['height']),
                f'header parse mismatch for {entry["file"]}',
            )
            seen_mimes.add(entry['mime'])
        self.assertEqual(seen_mimes, {'image/png', 'image/jpeg', 'image/gif', 'image/webp'})

    def test_malicious_and_oversized_image_samples_are_rejected(self):
        manifest = json.loads((FIXTURE_DIR / 'manifest.json').read_text(encoding='utf-8'))
        for entry in manifest['media_samples']['malicious']:
            raw = (FIXTURE_DIR / entry['file']).read_bytes()
            self.assertIsNone(
                parse_image_header_stdlib(raw),
                f'malicious/invalid sample {entry["file"]} ({entry["reason"]}) must be rejected',
            )
        for bad in (b'', b'not an image', b'\x89PNG\r\n\x1a\n\x00\x00', b'RIFF\x00\x00\x00\x00WEBP'):
            self.assertIsNone(parse_image_header_stdlib(bad))


class WebXSSStaticGateTests(unittest.TestCase):
    def test_current_web_v11_passes_xss_gate_zero_false_positives(self):
        self.assertEqual(linter.check_web_xss_invariants(ROOT), [])

    def test_allows_safe_positive_html_svg_and_js_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11' / 'icons').mkdir(parents=True)
            (root / 'web-v11' / 'index.html').write_text(
                '<!DOCTYPE html><html><head><title>Safe</title></head><body>\n'
                '<!-- <script>alert(1)</script> <button onclick="evil()">comment</button> -->\n'
                '<button type="button" data-on-click="ok">收藏</button>\n'
                '<script src="lib.js"></script>\n'
                '<script src="features/favorites.js?v=abc123"></script>\n'
                '</body></html>\n',
                encoding='utf-8',
            )
            (root / 'web-v11' / 'icons' / 'star.svg').write_text(
                '<svg viewBox="0 0 24 24" fill="none"><polygon points="12 2 15 9 22 9"/></svg>\n',
                encoding='utf-8',
            )
            (root / 'web-v11' / 'app.js').write_text(
                "'use strict';\n"
                "// Never call eval('1') or new Function('return 1') or inject <script>alert(1)</script>\n"
                "/* Block comment with onclick=\"evil()\" and eval(x) */\n"
                "const rx = /eval\\(|new\\s+Function\\(|<script|\\bonclick=/i;\n"
                "const ratio = 100 / 2 / 5;\n"
                "function helper(btn, label) {\n"
                "  btn.onclick = () => label;\n"
                "  return `<button type=\"button\" data-fav=\"${label}\">收藏</button>`;\n"
                "}\n",
                encoding='utf-8',
            )
            self.assertEqual(linter.check_web_xss_invariants(root), [])

    def test_rejects_inline_script_tags_and_unsafe_script_src(self):
        cases = (
            ('<script>alert(1)</script>', 'inline <script> without src'),
            ('<SCRIPT type="module">import "./x.js";</SCRIPT>', 'inline <script> without src'),
            ('<script src="app.js">alert(1)</script>', 'inline body inside <script>'),
            ('<script src="javascript:alert(1)"></script>', 'non-local or unsafe <script src>'),
        )
        for snippet, expected in cases:
            with self.subTest(snippet=snippet):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    (root / 'web-v11').mkdir()
                    (root / 'web-v11' / 'index.html').write_text(f'<html><body>{snippet}</body></html>', encoding='utf-8')
                    errors = linter.check_web_xss_invariants(root)
                    self.assertTrue(any(expected in e for e in errors), f'expected {expected!r} in {errors}')

    def test_rejects_inline_html_and_svg_event_handlers_and_javascript_uri(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11' / 'icons').mkdir(parents=True)
            (root / 'web-v11' / 'index.html').write_text(
                '<button OnClick="evil()">x</button>\n'
                '<img src="a.png" onerror="alert(1)">\n'
                '<a href="javascript:alert(1)">bad</a>\n',
                encoding='utf-8',
            )
            (root / 'web-v11' / 'icons' / 'bad.svg').write_text(
                '<svg onload="alert(1)"><rect width="1" height="1"/></svg>\n',
                encoding='utf-8',
            )
            errors = linter.check_web_xss_invariants(root)
            joined = '\n'.join(errors)
            self.assertIn('onclick=', joined)
            self.assertIn('onerror=', joined)
            self.assertIn('javascript: URI', joined)
            self.assertIn('onload=', joined)

    def test_rejects_js_eval_new_function_and_template_xss_injection(self):
        cases = (
            ("const a = eval('1+1');\n", 'eval()'),
            ("const b = window.eval('1');\n", 'eval()'),
            ("const c = (0, eval)('1');\n", 'eval()'),
            ("const d = `${eval('1')}`;\n", 'eval()'),
            ("const f = new Function('a', 'return a');\n", 'new Function()'),
            ("const g = Function('return 1');\n", 'new Function()'),
            ("const h = new globalThis.Function('return 1');\n", 'new Function()'),
            ("const s = '<script>alert(1)</script>';\n", 'inline <script> in JS string literal'),
            ("const t = `<img src=\"${u}\" onerror=\"alert(1)\">`;\n", 'inline HTML on*= handler in JS string literal'),
        )
        for js_code, expected in cases:
            with self.subTest(js_code=js_code.strip()):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    (root / 'web-v11').mkdir()
                    (root / 'web-v11' / 'bad.js').write_text(js_code, encoding='utf-8')
                    errors = linter.check_web_xss_invariants(root)
                    self.assertTrue(any(expected in e for e in errors), f'expected {expected!r} in {errors}')


if __name__ == '__main__':
    unittest.main()
