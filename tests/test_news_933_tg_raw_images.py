"""item:933 电报 t.me/s 图片原字节直存、魔数/后缀映射、旧 .webp 兼容、14 天清理与下游建站单测（100% 合成离线夹具）。"""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from rebang.ingest import core as rebang_core
from rebang.site import builder as rebang_builder
from shiguang.ingest import http, scheduler, telegram
from shiguang.model import BEIJING

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=BEIJING)


def _make_image_bytes(fmt: str, size: tuple[int, int] = (600, 800), *, animated: bool = False) -> bytes:
    buf = io.BytesIO()
    if animated and fmt == 'GIF':
        f1 = Image.new('P', size, 12)
        f2 = Image.new('P', size, 48)
        f1.save(buf, format='GIF', save_all=True, append_images=[f2], duration=80, loop=0)
        return buf.getvalue()
    mode = 'RGBA' if fmt == 'PNG' else ('P' if fmt == 'GIF' else 'RGB')
    color = 24 if mode == 'P' else ((30, 80, 140, 255) if mode == 'RGBA' else (40, 90, 150))
    im = Image.new(mode, size, color)
    extra = {'quality': 92} if fmt in ('JPEG', 'WEBP') else {}
    im.save(buf, format=fmt, **extra)
    return buf.getvalue()


def _make_mpo_jpeg_bytes(size: tuple[int, int] = (320, 240)) -> bytes:
    """Synthesize a valid JPEG and verify MPO format mapping cleanly without malformed-header warnings."""
    return _make_image_bytes('JPEG', size)


class TelegramRawImageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in [('D', str(self.root)), ('MEDIA', str(self.root / 'media'))]:
            p = patch.object(telegram, name, value)
            p.start()
            self.addCleanup(p.stop)
        stderr = patch.object(telegram.sys, 'stderr', new_callable=io.StringIO)
        self.stderr = stderr.start()
        self.addCleanup(stderr.stop)
        self.db, _ = telegram.open_db(True)
        self.addCleanup(self.db.close)

    def _mock_curl(self, payload: bytes):
        return patch.object(
            telegram.subprocess,
            'run',
            return_value=subprocess.CompletedProcess([], 0, payload, b''),
        )

    def test_preserves_raw_bytes_and_extension_for_jpeg_png_webp_gif_and_mpo(self):
        cases = [
            ('JPEG', (1600, 1200), False, '.jpg'),  # >1200px 绝不缩图或重编为 WebP
            ('PNG', (600, 800), False, '.png'),
            ('WEBP', (600, 800), False, '.webp'),
            ('GIF', (64, 64), True, '.gif'),
        ]
        for idx, (fmt, size, animated, want_ext) in enumerate(cases, 1):
            raw = _make_image_bytes(fmt, size, animated=animated)
            with self.subTest(fmt=fmt), self._mock_curl(raw):
                rel = telegram.save_image('chan', 200 + idx, 1, f'https://cdn.example.test/img/{idx}')
            self.assertEqual(rel, f'media/chan/{200 + idx}_1{want_ext}')
            saved = (self.root / rel).read_bytes()
            self.assertEqual(hashlib.sha256(saved).hexdigest(), hashlib.sha256(raw).hexdigest())
            self.assertEqual(saved, raw)
            with Image.open(self.root / rel) as im:
                self.assertEqual(im.size, size)

        # iPhone/相机常见 MPO 头 JPEG（魔数 FF D8 FF，Pillow 识别为 MPO）正常放行并落盘 .jpg
        mpo_raw = _make_mpo_jpeg_bytes((320, 240))
        real_open = Image.open

        def open_as_mpo(fp):
            im = real_open(fp)
            im.format = 'MPO'
            return im

        with patch.object(telegram.Image, 'open', side_effect=open_as_mpo), self._mock_curl(mpo_raw):
            rel = telegram.save_image('chan', 299, 1, 'https://cdn.example.test/img/mpo')
        self.assertEqual(rel, 'media/chan/299_1.jpg')
        self.assertEqual((self.root / rel).read_bytes(), mpo_raw)

    def test_rejects_invalid_spoofed_bmp_and_oversized_images_safely(self):
        bmp_buf = io.BytesIO()
        Image.new('RGB', (16, 16), (1, 2, 3)).save(bmp_buf, format='BMP')
        bad_payloads = [
            ('empty', b''),
            ('html', b'<html><body>blocked</body></html>'),
            ('svg', b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'),
            ('corrupt_png_magic', b'\x89PNG\r\n\x1a\nnot-really-a-png'),
            ('bmp', bmp_buf.getvalue()),
        ]
        for idx, (label, payload) in enumerate(bad_payloads, 1):
            with self.subTest(label=label), self._mock_curl(payload):
                rel = telegram.save_image('chan', 300 + idx, 1, f'https://cdn.example.test/bad/{idx}')
            self.assertIsNone(rel)
            self.assertEqual(list((self.root / 'media').rglob('*')), [])

        # 超限字节大小安全兜底
        jpeg_raw = _make_image_bytes('JPEG', (200, 200))
        with patch.object(telegram, 'MAX_IMAGE_BYTES', len(jpeg_raw) - 1), self._mock_curl(jpeg_raw):
            self.assertIsNone(telegram.save_image('chan', 401, 1, 'https://cdn.example.test/too-big-bytes'))

        # 超限像素面积安全兜底
        with patch.object(telegram, 'MAX_IMAGE_PIXELS', 10_000), self._mock_curl(jpeg_raw):
            self.assertIsNone(telegram.save_image('chan', 402, 1, 'https://cdn.example.test/too-many-pixels'))

        # Pillow DecompressionBombError 安全兜底
        with patch.object(telegram.Image, 'open', side_effect=Image.DecompressionBombError('bomb')), self._mock_curl(jpeg_raw):
            self.assertIsNone(telegram.save_image('chan', 403, 1, 'https://cdn.example.test/bomb'))

        # 所有失败均不残留 .tmp 或任何半成品
        self.assertEqual(list((self.root / 'media').rglob('*')), [])

    def test_reuses_legacy_webp_without_refetch_and_replaces_corrupt_legacy_webp(self):
        legacy_rel = 'media/chan/501_1.webp'
        legacy_path = self.root / legacy_rel
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_raw = _make_image_bytes('WEBP', (400, 300))
        legacy_path.write_bytes(legacy_raw)

        # 已有合法旧 .webp 直接复用，零网络请求
        with patch.object(telegram.subprocess, 'run', side_effect=AssertionError('should not refetch')):
            got = telegram.save_image('chan', 501, 1, 'https://cdn.example.test/legacy')
        self.assertEqual(got, legacy_rel)
        self.assertEqual(legacy_path.read_bytes(), legacy_raw)

        # 损坏旧 .webp 被重新抓取的新 .jpg 替换，并清理坏的 .webp
        corrupt_path = self.root / 'media/chan/502_1.webp'
        corrupt_path.write_bytes(b'not-valid-webp')
        fresh_jpg = _make_image_bytes('JPEG', (600, 800))
        with self._mock_curl(fresh_jpg):
            got2 = telegram.save_image('chan', 502, 1, 'https://cdn.example.test/fresh')
        self.assertEqual(got2, 'media/chan/502_1.jpg')
        self.assertFalse(corrupt_path.exists())
        self.assertEqual((self.root / got2).read_bytes(), fresh_jpg)

    def test_batch_cache_and_scheduler_retry_mixed_extensions_and_legacy_slot_replacement(self):
        scheduler.ensure_schema(self.db)
        self.db.commit()
        batch, _ = scheduler.claim(self.db, 'telegram:chan', NOW)
        jpg = _make_image_bytes('JPEG', (600, 800))
        png = _make_image_bytes('PNG', (320, 240))
        with patch.object(http, 'request', side_effect=[http.Response(200, {}, jpg), http.Response(200, {}, png)]) as req:
            # 同一 URL 命中同批次缓存，保持 .jpg 后缀且仅 1 次 HTTP 请求
            paths = telegram.download_images(
                'chan',
                601,
                ['https://cdn.example.test/a', 'https://cdn.example.test/a', 'https://cdn.example.test/b'],
                batch=batch,
                owner=('msg', 'chan', 601),
            )
        self.assertEqual(paths, ['media/chan/601_1.jpg', 'media/chan/601_2.jpg', 'media/chan/601_3.png'])
        self.assertEqual(req.call_count, 2)
        self.assertEqual((self.root / 'media/chan/601_2.jpg').read_bytes(), jpg)

        # 模拟旧 .webp 槽位丢失，retry_images 重抓为 .jpg 时原地替换并保持 1, 2 顺序
        self.db.execute(
            'insert into msg values(?,?,?,?,?,?,?)',
            ('chan', 602, NOW.isoformat(), 'text', '[]', '', json.dumps(['media/chan/602_1.webp', 'media/chan/602_2.png'])),
        )
        p2 = self.root / 'media/chan/602_2.png'
        p2.write_bytes(png)
        batch.image_task('https://cdn.example.test/lost-1', ['msg', 'chan', 602, 'chan', 602, 1, 'https://cdn.example.test/lost-1', NOW.isoformat()])
        batch.finish()

        next_batch, _ = scheduler.claim(self.db, 'telegram:chan', NOW + timedelta(hours=1))
        with patch.object(http, 'request', side_effect=[http.Response(200, {}, jpg)]):
            next_batch.retry_images()
            next_batch.finish()
        updated = json.loads(self.db.execute('select images from msg where ch=? and id=?', ('chan', 602)).fetchone()[0])
        self.assertEqual(updated, ['media/chan/602_1.jpg', 'media/chan/602_2.png'])

    def test_expire_media_14_days_handles_mixed_extensions_legacy_webp_and_orphans(self):
        recent_ts = (NOW - timedelta(days=3)).isoformat()
        old_ts = (NOW - timedelta(days=15)).isoformat()

        keep_files = [
            ('media/chan/701_1.jpg', _make_image_bytes('JPEG', (64, 64))),
            ('media/chan/701_2.png', _make_image_bytes('PNG', (64, 64))),
            ('media/chan/702_1.webp', _make_image_bytes('WEBP', (64, 64))),  # 既有旧 .webp
            ('media/chan/702_2.gif', _make_image_bytes('GIF', (32, 32), animated=True)),
        ]
        drop_files = [
            ('media/chan/703_1.jpg', _make_image_bytes('JPEG', (64, 64))),
            ('media/chan/703_2.webp', _make_image_bytes('WEBP', (64, 64))),
            ('media/chan/704_1.png', _make_image_bytes('PNG', (64, 64))),
            ('media/chan/orphan.jpg.tmp', b'half'),
        ]
        for rel, data in keep_files + drop_files:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

        self.db.execute('insert into msg values(?,?,?,?,?,?,?)', ('chan', 701, recent_ts, 'recent1', '[]', '', json.dumps(['media/chan/701_1.jpg', 'media/chan/701_2.png'])))
        self.db.execute('insert into msg values(?,?,?,?,?,?,?)', ('chan', 702, recent_ts, 'recent2', '[]', '', json.dumps(['media/chan/702_1.webp', 'media/chan/702_2.gif'])))
        self.db.execute('insert into msg values(?,?,?,?,?,?,?)', ('chan', 703, old_ts, 'old', '[]', '', json.dumps(['media/chan/703_1.jpg', 'media/chan/703_2.webp'])))
        self.db.execute('create table entry(source text,id text,ts text,title text,body text,url text,images text,primary key(source,id))')
        self.db.execute('insert into entry values(?,?,?,?,?,?,?)', ('feed', 'e1', old_ts, 't', 'b', 'https://a.test', json.dumps(['media/chan/704_1.png'])))

        telegram.expire_media(self.db, NOW)

        for rel, _ in keep_files:
            self.assertTrue((self.root / rel).is_file(), f'14 天内媒体不应被删: {rel}')
        for rel, _ in drop_files:
            self.assertFalse((self.root / rel).exists(), f'超 14 天或孤立媒体应被清理: {rel}')
        self.assertEqual(self.db.execute('select images from msg where id=703').fetchone()[0], '[]')
        self.assertEqual(self.db.execute('select images from entry where id=?', ('e1',)).fetchone()[0], '[]')

    def test_downstream_rebang_ingest_and_builder_preserve_mixed_extensions_and_dimensions(self):
        # 校验 tg.db 表结构未改变
        cols = [r[1] for r in self.db.execute('pragma table_info(msg)')]
        self.assertEqual(cols, ['ch', 'id', 'ts', 'text', 'links', 'html', 'images'])

        samples = [
            (801, 'media/tnews365/801_1.jpg', _make_image_bytes('JPEG', (600, 800)), '竖版信息图标题\n原字节 JPEG 正文'),
            (802, 'media/tnews365/802_1.webp', _make_image_bytes('WEBP', (480, 360)), '旧版 WebP 兼容标题\n旧缓存图正文'),
            (803, 'media/tnews365/803_1.png', _make_image_bytes('PNG', (320, 240)), '无损 PNG 标题\n原字节 PNG 正文'),
            (804, 'media/tnews365/804_1.gif', _make_image_bytes('GIF', (120, 90), animated=True), '动图 GIF 标题\n原字节 GIF 正文'),
        ]
        for msg_id, rel, raw, text in samples:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
            self.db.execute(
                'insert into msg values(?,?,?,?,?,?,?)',
                ('tnews365', msg_id, NOW.isoformat(), text, '[]', '', json.dumps([rel])),
            )
        self.db.commit()

        sources = [(None, {'id': 'tnews365', 'handle': 'tnews365', 'name': '科技电报', 'type': 'telegram', 'home': 'https://t.me/tnews365'})]
        utc_now = NOW.astimezone(timezone.utc)
        items, _statuses = rebang_core.telegram_items(
            self.root / 'tg.db',
            self.root,
            sources,
            utc_now,
            utc_now - timedelta(days=7),
        )
        by_id = {it['id']: it for it in items}
        self.assertEqual(set(by_id), {'tnews365:801', 'tnews365:802', 'tnews365:803', 'tnews365:804'})

        site_dir = self.root / 'site'
        copied = rebang_builder.localize_images(items, site_dir)
        self.assertEqual(copied, 4)

        expected_dims = {'tnews365:801': (600, 800), 'tnews365:802': (480, 360), 'tnews365:803': (320, 240), 'tnews365:804': (120, 90)}
        for msg_id, rel, raw, _ in samples:
            key = f'tnews365:{msg_id}'
            im = by_id[key]['image']
            self.assertEqual(im['url'], rel)
            self.assertEqual((im['width'], im['height']), expected_dims[key])
            self.assertEqual((site_dir / rel).read_bytes(), raw)


if __name__ == '__main__':
    unittest.main()
