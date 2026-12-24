"""Offline unit, red-team, and empty-environment restore drill tests for item:925 L3 ops assets.

100% offline, zero network calls, zero real keys, zero touches to DO/Mini/production.
Covers:
- tools/fav_backup_do.py (initial backup, no-change heartbeat, 3-file rotation, disk-low refusal + cleanup, key guards)
- tools/fav_backup_check.py (7d+4w cross-month/year rotation, 1-byte tamper, >3h heartbeat/lag/disk alerts, health.json guard)
- tools/verify_fav_restore.py (end-to-end synthetic DB backup -> decrypt -> wipe sessions -> reset password -> HTTP & ZIP drill)
- deploy/fav-do-setup.sh, deploy/fav-do-deploy.sh, tools/fav_backup_pull.sh (bash -n + offline functional tests)
- systemd units, nginx templates, launchd plist, and Python 3.10 stdlib AST audit.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import plistlib
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rebang.fav_server import (
    FavApplication,
    FavConfig,
    make_tcp_server,
    write_owner_file,
)
from tools import fav_backup_check, fav_backup_do, verify_fav_restore

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'fav_synthetic'
DEPLOY_DIR = ROOT / 'deploy'
TOOLS_DIR = ROOT / 'tools'
DOCS_DIR = ROOT / 'docs'

# Synthetic test-only bech32-shaped public key (NOT a real key)
FAKE_AGE_PUB = 'age1' + ('q' * 58)
FAKE_AGE_SEC = 'AGE-SECRET-KEY-1' + ('Q' * 58)
FAKE_SSH_ED25519_PUB = 'ssh-ed25519 ' + ('A' * 68) + ' test-mini@example.test'


def _write_mock_age_bin(directory: Path, *, fail_encrypt: bool = False) -> Path:
    """Create an executable mock `age` CLI supporting `-r <pub> -o <out> <in>` and `-d -i <id> -o <out> <in>`."""
    script = directory / ('mock-age-fail' if fail_encrypt else 'mock-age')
    code = f"""#!{sys.executable}
import hashlib
import hmac
import sys
from pathlib import Path

MAGIC = b'MOCK-AGE-V1\\n'
FAIL_ENCRYPT = {fail_encrypt!r}
args = sys.argv[1:]

if '-d' in args:
    i_idx = args.index('-i')
    o_idx = args.index('-o')
    id_file = Path(args[i_idx + 1])
    out_file = Path(args[o_idx + 1])
    in_file = Path(args[-1])
    sec_lines = [ln.strip() for ln in id_file.read_text(encoding='utf-8').splitlines() if ln.strip() and not ln.strip().startswith('#')]
    if not sec_lines or not sec_lines[0].startswith('AGE-SECRET-KEY-'):
        sys.stderr.write('invalid identity\\n')
        raise SystemExit(1)
    key = hashlib.sha256(sec_lines[0].encode('utf-8')).digest()
    blob = in_file.read_bytes()
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 32:
        sys.stderr.write('corrupt ciphertext header\\n')
        raise SystemExit(1)
    mac = blob[len(MAGIC):len(MAGIC) + 32]
    cipher = blob[len(MAGIC) + 32:]
    expected_mac = hmac.new(key, cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected_mac):
        sys.stderr.write('ciphertext MAC verification failed\\n')
        raise SystemExit(1)
    # Deterministic stream XOR (test-only mock exercising subprocess interface contract)
    out = bytearray(len(cipher))
    for idx, b in enumerate(cipher):
        out[idx] = b ^ key[idx % len(key)]
    out_file.write_bytes(bytes(out))
    raise SystemExit(0)

if FAIL_ENCRYPT:
    sys.stderr.write('simulated age encryption failure\\n')
    raise SystemExit(1)

recipients = []
idx = 0
out_path = None
in_path = None
while idx < len(args):
    tok = args[idx]
    if tok == '-r':
        recipients.append(args[idx + 1])
        idx += 2
    elif tok == '-o':
        out_path = Path(args[idx + 1])
        idx += 2
    else:
        in_path = Path(tok)
        idx += 1

if not recipients or out_path is None or in_path is None:
    sys.stderr.write('bad mock-age arguments\\n')
    raise SystemExit(2)

# Bind encryption key to the matching synthetic test secret derived from recipient
sec_equiv = 'AGE-SECRET-KEY-1' + recipients[0][4:].upper()
key = hashlib.sha256(sec_equiv.encode('utf-8')).digest()
plain = in_path.read_bytes()
cipher = bytearray(len(plain))
for i, b in enumerate(plain):
    cipher[i] = b ^ key[i % len(key)]
mac = hmac.new(key, bytes(cipher), hashlib.sha256).digest()
out_path.write_bytes(MAGIC + mac + bytes(cipher))
raise SystemExit(0)
"""
    script.write_text(code, encoding='utf-8')
    os.chmod(script, 0o755)
    return script


def _build_synthetic_vault(tmp_dir: Path) -> dict[str, object]:
    """Build a realistic synthetic L1 favorites SQLite DB with bilingual article, 5 images, X post, trashed item, and session."""
    db_path = tmp_dir / 'db' / 'favorites.sqlite3'
    auth_path = tmp_dir / 'auth' / 'owner.json'
    write_owner_file(auth_path, 'initial-test-pass-925', iterations=10_000, now_ts=1_798_000_000.0)

    cfg = FavConfig(
        db_path=db_path,
        auth_path=auth_path,
        site_root=FIXTURE_DIR / 'site_live',
        site_prev_root=FIXTURE_DIR / 'site_prev',
        static_reserve_bytes=0,
        pbkdf2_iterations=10_000,
        enforce_permissions=True,
        now_fn=lambda: 1_798_000_000.0,
    )
    app = FavApplication(cfg)
    app.startup_check()

    # Create a pre-disaster active session (must be wiped during restore)
    old_token, _sess = app.auth.create_session('old-iphone-pre-disaster')

    # S1: Bilingual long article + 5 local images
    c1, r1 = app.service.op_save({
        'op_id': 'l3-seed-s1',
        'item_type': 'news',
        'item_id': 'mit-news-ai:s1-translated-long',
    })
    assert c1 == 200, r1
    assert r1['orig_status'] == 'saved'
    assert r1['media_saved_count'] == 5

    # S2: X post with 0 local images
    c2, r2 = app.service.op_save({
        'op_id': 'l3-seed-s2',
        'item_type': 'post',
        'item_id': 'x-karpathy:s2-x-remote-images',
    })
    assert c2 == 200, r2
    assert r2['media_saved_count'] == 0

    # S4: Preview-only blog saved then trashed (must NOT be resurrected after restore)
    c4, r4 = app.service.op_save({
        'op_id': 'l3-seed-s4',
        'item_type': 'post',
        'item_id': 'blog-codingnow:s4-preview-policy',
    })
    assert c4 == 200, r4
    ct, rt = app.service.op_trash({
        'op_id': 'l3-seed-s4-trash',
        'favorite_id': r4['favorite_id'],
        'expected_rev': r4['rev'],
    })
    assert ct == 200, rt

    return {
        'db_path': db_path,
        'auth_path': auth_path,
        'old_session_token': old_token,
        's1_fav_id': r1['favorite_id'],
        's2_fav_id': r2['favorite_id'],
        'trashed_fav_id': r4['favorite_id'],
        'app': app,
    }


class TestFavDoBackup(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='sgfav-l3-do-'))
        self.mock_age = _write_mock_age_bin(self.tmp)
        self.recipient_file = self.tmp / 'backup-recipient.pub'
        self.recipient_file.write_text(f'# public recipient\n{FAKE_AGE_PUB}\n', encoding='utf-8')
        self.backups_dir = self.tmp / 'backups'
        self.seed = _build_synthetic_vault(self.tmp)
        self.db_path = self.seed['db_path']
        assert isinstance(self.db_path, Path)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _bump_rev(self, new_rev: int) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES ('server_rev', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(new_rev),),
            )
            conn.commit()
        finally:
            conn.close()

    def test_first_backup_no_change_heartbeat_and_rotation_keep_3(self) -> None:
        t0 = 1_798_000_100.0
        rc, st1 = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=self.recipient_file,
            keep=3,
            static_reserve_bytes=1024,
            age_bin=str(self.mock_age),
            now_fn=lambda: t0,
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc, 0)
        self.assertTrue(st1['ok'])
        self.assertTrue(st1['backup_created'])
        self.assertIsNotNone(st1['latest_file'])
        self.assertIsNotNone(st1['latest_sha256'])
        first_file = str(st1['latest_file'])
        self.assertTrue((self.backups_dir / first_file).is_file())
        self.assertTrue((self.backups_dir / (first_file + '.sha256')).is_file())
        self.assertEqual(stat.S_IMODE((self.backups_dir / first_file).stat().st_mode), 0o640)

        # Verify schema_meta updated in DB
        conn = sqlite3.connect(str(self.db_path))
        try:
            meta = dict(conn.execute("SELECT key, value FROM schema_meta").fetchall())
        finally:
            conn.close()
        self.assertEqual(int(meta['last_local_backup_rev']), int(st1['server_rev']))
        self.assertEqual(meta['last_local_backup_at'], st1['checked_at'])

        # No-change cycle: must NOT create a new package, MUST update status.json checked_at
        t1 = t0 + 1800.0
        rc2, st2 = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=self.recipient_file,
            keep=3,
            static_reserve_bytes=1024,
            age_bin=str(self.mock_age),
            now_fn=lambda: t1,
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc2, 0)
        self.assertTrue(st2['ok'])
        self.assertFalse(st2['backup_created'])
        self.assertEqual(st2['latest_file'], first_file)
        self.assertNotEqual(st2['checked_at'], st1['checked_at'])
        age_files = sorted(p.name for p in self.backups_dir.glob('fav-*.sqlite3.age'))
        self.assertEqual(age_files, [first_file])

        # 5 consecutive rev bumps -> DO must keep strictly the latest 3 encrypted packages
        created_names: list[str] = [first_file]
        base_rev = int(st1['server_rev'])
        for idx in range(1, 6):
            self._bump_rev(base_rev + idx)
            ts = t1 + idx * 600.0
            rci, sti = fav_backup_do.run_do_backup(
                db_path=self.db_path,
                backups_dir=self.backups_dir,
                recipient_file=self.recipient_file,
                keep=3,
                static_reserve_bytes=1024,
                age_bin=str(self.mock_age),
                now_fn=lambda ts=ts: ts,
                free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
            )
            self.assertEqual(rci, 0)
            self.assertTrue(sti['backup_created'])
            created_names.append(str(sti['latest_file']))

        remaining_age = sorted(p.name for p in self.backups_dir.glob('fav-*.sqlite3.age'))
        remaining_sha = sorted(p.name for p in self.backups_dir.glob('fav-*.sqlite3.age.sha256'))
        self.assertEqual(len(remaining_age), 3)
        self.assertEqual(remaining_age, sorted(created_names[-3:]))
        self.assertEqual(remaining_sha, [n + '.sha256' for n in remaining_age])

        # Zero temp residue in backups_dir or db_path.parent
        self.assertEqual(list(self.backups_dir.glob('.*.tmp')), [])
        self.assertEqual(list(self.db_path.parent.glob('.fav-backup-plain-*')), [])

    def test_insufficient_disk_refuses_backup_and_cleans_temps(self) -> None:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        stale_tmp = self.backups_dir / '.fav-stale.tmp'
        stale_tmp.write_bytes(b'stale')
        db_size = self.db_path.stat().st_size
        reserve = int(2.5 * 1024 * 1024 * 1024)
        # Just 1 byte short of 2 * db_size + reserve
        short_free = 2 * db_size + reserve - 1

        rc, st = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=self.recipient_file,
            static_reserve_bytes=reserve,
            age_bin=str(self.mock_age),
            now_fn=lambda: 1_798_001_000.0,
            free_bytes_fn=lambda _p: short_free,
        )
        self.assertEqual(rc, 3)
        self.assertFalse(st['ok'])
        self.assertEqual(st['error'], 'insufficient_disk_space')
        self.assertFalse(st['backup_created'])
        self.assertFalse(stale_tmp.exists())
        self.assertEqual(list(self.backups_dir.glob('fav-*.sqlite3.age')), [])
        status_doc = json.loads((self.backups_dir / 'status.json').read_text(encoding='utf-8'))
        self.assertEqual(status_doc['error'], 'insufficient_disk_space')

    def test_rejects_private_key_in_recipient_and_cleans_on_age_failure(self) -> None:
        bad_key_file = self.tmp / 'leaked-secret.txt'
        bad_key_file.write_text(f'{FAKE_AGE_SEC}\n', encoding='utf-8')
        rc, st = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=bad_key_file,
            static_reserve_bytes=0,
            age_bin=str(self.mock_age),
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc, 1)
        self.assertFalse(st['ok'])
        self.assertIn('AGE-SECRET-KEY-', str(st['error']))

        # Simulate age encryption failure -> plaintext temp dir and staged .tmp MUST be removed
        fail_age = _write_mock_age_bin(self.tmp, fail_encrypt=True)
        rc2, st2 = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=self.recipient_file,
            static_reserve_bytes=0,
            age_bin=str(fail_age),
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc2, 1)
        self.assertFalse(st2['ok'])
        self.assertEqual(list(self.db_path.parent.glob('.fav-backup-plain-*')), [])
        self.assertEqual(list(self.backups_dir.glob('.*.tmp')), [])

        # Reject /var/www destination
        with self.assertRaises(ValueError):
            fav_backup_do.run_do_backup(
                db_path=self.db_path,
                backups_dir=Path('/var/www/news.kwinweng.com/backups'),
                recipient_file=self.recipient_file,
            )


class TestFavMiniCheckAndRotation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='sgfav-l3-mini-'))
        self.stage = self.tmp / 'stage'
        self.stage.mkdir(parents=True)
        self.state_file = self.tmp / 'state' / 'fav-backup-ops-status.json'

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add_backup(self, dt: datetime, rev: int, payload: bytes | None = None) -> Path:
        stamp = dt.strftime('%Y%m%dT%H%M%SZ')
        name = f'fav-{stamp}-rev{rev}.sqlite3.age'
        age_path = self.stage / name
        raw = payload if payload is not None else f'cipher-{stamp}-rev{rev}'.encode()
        age_path.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        (self.stage / (name + '.sha256')).write_text(f'{digest}  {name}\n', encoding='utf-8')
        return age_path

    def _write_status(
        self,
        *,
        checked_at: datetime,
        server_rev: int,
        latest_rev: int | None = None,
        last_local_backup_at: datetime | None = None,
        disk_free_bytes: int = 6 * 1024 * 1024 * 1024,
        db_bytes: int = 10 * 1024 * 1024,
        ok: bool = True,
    ) -> None:
        doc = {
            'schema': 'rebang.fav-backup-status/1',
            'checked_at': checked_at.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'ok': ok,
            'error': None if ok else 'simulated_error',
            'server_rev': server_rev,
            'latest_rev': server_rev if latest_rev is None else latest_rev,
            'last_local_backup_at': (last_local_backup_at or checked_at).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'disk_free_bytes': disk_free_bytes,
            'db_bytes': db_bytes,
        }
        (self.stage / 'status.json').write_text(json.dumps(doc), encoding='utf-8')

    def test_cross_month_and_year_7d_plus_4w_rotation(self) -> None:
        # Sunday 2027-01-10 (ISO week 2027-W01): spans Dec 2026 -> Jan 2027
        now_dt = datetime(2027, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
        rev = 1
        # Create 45 days of backups (2026-11-27 .. 2027-01-10), with 2 backups/day on the last 10 days
        for days_ago in range(44, -1, -1):
            day = now_dt - timedelta(days=days_ago)
            if days_ago < 10:
                self._add_backup(day.replace(hour=8, minute=0), rev)
                rev += 1
            self._add_backup(day.replace(hour=20, minute=0), rev)
            rev += 1
        latest_rev = rev - 1
        self._write_status(checked_at=now_dt - timedelta(minutes=10), server_rev=latest_rev)

        rc, report = fav_backup_check.run_mini_backup_check(
            stage_dir=self.stage,
            state_file=self.state_file,
            now_fn=lambda: now_dt.timestamp(),
        )
        self.assertEqual(rc, 0)
        self.assertTrue(report['healthy'])

        # Expect exact 7 daily (Jan 4..Jan 10 at 20:00) + 4 prior ISO weekly Sundays
        # (2027-01-03 W53, 2026-12-27 W52, 2026-12-20 W51, 2026-12-13 W50) = 11 files
        retained_files = report['retained_files']
        self.assertEqual(len(retained_files), 11)
        retained_dates = sorted(
            datetime.strptime(n.split('-')[1], '%Y%m%dT%H%M%SZ').strftime('%Y-%m-%dT%H:%M')
            for n in retained_files
        )
        expected_dates = [
            '2026-12-13T20:00',  # W50
            '2026-12-20T20:00',  # W51
            '2026-12-27T20:00',  # W52
            '2027-01-03T20:00',  # W53
            '2027-01-04T20:00',  # daily 1
            '2027-01-05T20:00',  # daily 2
            '2027-01-06T20:00',  # daily 3
            '2027-01-07T20:00',  # daily 4
            '2027-01-08T20:00',  # daily 5
            '2027-01-09T20:00',  # daily 6
            '2027-01-10T20:00',  # daily 7
        ]
        self.assertEqual(retained_dates, expected_dates)
        on_disk = sorted(p.name for p in self.stage.glob('fav-*.sqlite3.age'))
        self.assertEqual(on_disk, sorted(retained_files))

    def test_tampered_1_byte_detected_by_sha256(self) -> None:
        now_dt = datetime(2027, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
        age_path = self._add_backup(now_dt - timedelta(minutes=15), rev=5)
        # Flip 1 byte in ciphertext
        raw = bytearray(age_path.read_bytes())
        raw[0] ^= 0x01
        age_path.write_bytes(bytes(raw))
        self._write_status(checked_at=now_dt - timedelta(minutes=5), server_rev=5)

        rc, report = fav_backup_check.run_mini_backup_check(
            stage_dir=self.stage,
            state_file=self.state_file,
            now_fn=lambda: now_dt.timestamp(),
        )
        self.assertEqual(rc, 10)
        self.assertFalse(report['healthy'])
        codes = {a['code'] for a in report['alerts']}
        self.assertIn('sha256_mismatch', codes)
        self.assertIsNone(report['mini_verified_rev'])

    def test_heartbeat_stale_rev_lag_and_disk_low_alerts(self) -> None:
        now_dt = datetime(2027, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
        self._add_backup(now_dt - timedelta(hours=5), rev=10)

        # Case 1: Fresh rev lag (< 3h) + healthy heartbeat -> NO alert
        self._write_status(
            checked_at=now_dt - timedelta(minutes=10),
            server_rev=11,
            latest_rev=10,
            last_local_backup_at=now_dt - timedelta(hours=5),
        )
        rc1, rep1 = fav_backup_check.run_mini_backup_check(
            stage_dir=self.stage,
            state_file=self.state_file,
            now_fn=lambda: now_dt.timestamp(),
        )
        self.assertEqual(rc1, 0)
        self.assertTrue(rep1['healthy'])
        self.assertIsNotNone(rep1['rev_lag_since'])

        # Case 2: 3h + 5min later still lagging at rev 10 < 11 -> server_rev_lag fires
        later_dt = now_dt + timedelta(hours=3, minutes=5)
        self._write_status(
            checked_at=later_dt - timedelta(minutes=5),
            server_rev=11,
            latest_rev=10,
            last_local_backup_at=now_dt - timedelta(hours=5),
        )
        rc2, rep2 = fav_backup_check.run_mini_backup_check(
            stage_dir=self.stage,
            state_file=self.state_file,
            now_fn=lambda: later_dt.timestamp(),
        )
        self.assertEqual(rc2, 10)
        self.assertIn('server_rev_lag', {a['code'] for a in rep2['alerts']})

        # Case 3: Heartbeat > 3h + DO disk low (< 3.0 GiB)
        self._write_status(
            checked_at=later_dt - timedelta(hours=3, minutes=1),
            server_rev=10,
            disk_free_bytes=2 * 1024 * 1024 * 1024,
        )
        rc3, rep3 = fav_backup_check.run_mini_backup_check(
            stage_dir=self.stage,
            state_file=self.state_file,
            now_fn=lambda: later_dt.timestamp(),
        )
        self.assertEqual(rc3, 10)
        codes3 = {a['code'] for a in rep3['alerts']}
        self.assertIn('heartbeat_stale', codes3)
        self.assertIn('do_disk_low', codes3)

    def test_refuses_public_health_json_and_external_volumes(self) -> None:
        with self.assertRaises(ValueError):
            fav_backup_check.run_mini_backup_check(
                stage_dir=self.stage,
                state_file=self.tmp / 'data' / 'health.json',
            )
        with self.assertRaises(ValueError):
            fav_backup_check.run_mini_backup_check(
                stage_dir=Path('/Volumes/kwin_SSD/fav-backup-stage'),
                state_file=self.state_file,
            )


class TestFavEmptyEnvRestoreDrill(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='sgfav-l3-rst-'))
        self.mock_age = _write_mock_age_bin(self.tmp)
        self.recipient_file = self.tmp / 'recipient.pub'
        self.recipient_file.write_text(f'{FAKE_AGE_PUB}\n', encoding='utf-8')
        self.identity_file = self.tmp / 'identity.key'
        self.identity_file.write_text(f'{FAKE_AGE_SEC}\n', encoding='utf-8')
        os.chmod(self.identity_file, 0o600)
        self.backups_dir = self.tmp / 'backups'
        self.seed = _build_synthetic_vault(self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_end_to_end_backup_tamper_detection_and_empty_env_restore(self) -> None:
        db_path = self.seed['db_path']
        assert isinstance(db_path, Path)
        old_token = str(self.seed['old_session_token'])

        # 1. Run DO backup script on synthetic vault
        rc_bk, st_bk = fav_backup_do.run_do_backup(
            db_path=db_path,
            backups_dir=self.backups_dir,
            recipient_file=self.recipient_file,
            static_reserve_bytes=0,
            age_bin=str(self.mock_age),
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc_bk, 0)
        backup_age = self.backups_dir / str(st_bk['latest_file'])
        backup_sha = self.backups_dir / (str(st_bk['latest_file']) + '.sha256')
        src_db_sha_before = hashlib.sha256(db_path.read_bytes()).hexdigest()
        backup_age_sha_before = hashlib.sha256(backup_age.read_bytes()).hexdigest()

        # 2. Tamper 1 byte in a copy -> restore verifier MUST fail immediately at SHA-256 stage
        tampered_dir = self.tmp / 'tampered'
        tampered_dir.mkdir()
        tampered_age = tampered_dir / backup_age.name
        tampered_sha = tampered_dir / backup_sha.name
        raw = bytearray(backup_age.read_bytes())
        raw[-1] ^= 0xFF
        tampered_age.write_bytes(bytes(raw))
        shutil.copy2(backup_sha, tampered_sha)

        rc_bad, rep_bad = verify_fav_restore.verify_fav_restore(
            backup_age=tampered_age,
            identity_file=self.identity_file,
            age_bin=str(self.mock_age),
        )
        self.assertNotEqual(rc_bad, 0)
        self.assertFalse(rep_bad['ok'])
        self.assertFalse(rep_bad['sha256_ok'])
        self.assertIn('ciphertext_sha256_mismatch', rep_bad['errors'])

        # 3. Full empty-environment restore drill over Unix Domain Socket
        rc_ok, rep_ok = verify_fav_restore.verify_fav_restore(
            backup_age=backup_age,
            identity_file=self.identity_file,
            age_bin=str(self.mock_age),
            transport='unix',
            old_session_tokens=[old_token],
        )
        self.assertEqual(rc_ok, 0, rep_ok)
        self.assertTrue(rep_ok['ok'])
        self.assertTrue(rep_ok['within_rto'])
        self.assertTrue(rep_ok['sha256_ok'])
        self.assertTrue(rep_ok['decrypt_ok'])
        self.assertTrue(rep_ok['integrity_ok'])
        self.assertTrue(rep_ok['foreign_keys_ok'])
        self.assertTrue(rep_ok['trashed_preserved'])
        self.assertEqual(rep_ok['counts']['favorites_active'], 2)
        self.assertEqual(rep_ok['counts']['favorites_trashed'], 1)
        self.assertEqual(rep_ok['media_blobs_verified'], 5)
        self.assertEqual(rep_ok['media_blobs_failed'], 0)
        self.assertGreaterEqual(rep_ok['old_sessions_wiped'], 1)
        self.assertEqual(rep_ok['sessions_after_wipe'], 0)

        hc = rep_ok['http_checks']
        self.assertTrue(hc['anonymous_rejected'])
        self.assertTrue(hc['old_sessions_rejected'])
        self.assertTrue(hc['login_ok'])
        self.assertTrue(hc['state_matches_db'])
        self.assertEqual(hc['items_readable'], 2)
        self.assertGreaterEqual(hc['bilingual_items_verified'], 1)
        self.assertEqual(hc['media_http_verified'], 5)
        self.assertTrue(hc['export_zip_ok'])
        self.assertTrue(hc['export_ticket_single_use'])
        self.assertEqual(hc['export_markdown_verified'], 3)
        self.assertEqual(hc['export_media_verified'], 5)

        # 4. Source DB & encrypted backup were NOT modified
        self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), src_db_sha_before)
        self.assertEqual(hashlib.sha256(backup_age.read_bytes()).hexdigest(), backup_age_sha_before)

        # 5. CLI entrypoint with --report-out over TCP transport
        report_file = self.tmp / 'restore-report.json'
        proc = subprocess.run(
            [
                sys.executable, str(TOOLS_DIR / 'verify_fav_restore.py'),
                '--backup-age', str(backup_age),
                '--identity-file', str(self.identity_file),
                '--age-bin', str(self.mock_age),
                '--transport', 'tcp',
                '--report-out', str(report_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        cli_rep = json.loads(report_file.read_text(encoding='utf-8'))
        self.assertTrue(cli_rep['ok'])

    def test_real_age_roundtrip_if_installed(self) -> None:
        age_path = shutil.which('age')
        keygen_path = shutil.which('age-keygen')
        if not age_path or not keygen_path:
            return
        real_id = self.tmp / 'real-age.key'
        real_pub = self.tmp / 'real-age.pub'
        kg = subprocess.run([keygen_path, '-o', str(real_id)], capture_output=True, text=True, check=True)
        pub_line = next(ln.split(':', 1)[1].strip() for ln in (kg.stderr + kg.stdout).splitlines() if 'public key:' in ln)
        real_pub.write_text(pub_line + '\n', encoding='utf-8')
        os.chmod(real_id, 0o600)

        rc_bk, st_bk = fav_backup_do.run_do_backup(
            db_path=self.seed['db_path'],  # type: ignore[arg-type]
            backups_dir=self.tmp / 'real-backups',
            recipient_file=real_pub,
            static_reserve_bytes=0,
            age_bin=age_path,
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc_bk, 0, st_bk)
        rc_ok, rep_ok = verify_fav_restore.verify_fav_restore(
            backup_age=self.tmp / 'real-backups' / str(st_bk['latest_file']),
            identity_file=real_id,
            age_bin=age_path,
        )
        self.assertEqual(rc_ok, 0, rep_ok)
        self.assertTrue(rep_ok['ok'])


class TestFavDeployScriptsAndStaticAudits(unittest.TestCase):
    def test_shell_scripts_bash_syntax(self) -> None:
        scripts = (
            DEPLOY_DIR / 'fav-do-setup.sh',
            DEPLOY_DIR / 'fav-do-deploy.sh',
            TOOLS_DIR / 'fav_backup_pull.sh',
        )
        for script in scripts:
            self.assertTrue(script.is_file(), f'missing script: {script}')
            proc = subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f'bash -n failed for {script}: {proc.stderr}')

    def test_setup_script_check_only_and_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-l3-setup-') as td:
            tmp = Path(td)
            ssh_pub = tmp / 'reader.pub'
            ssh_pub.write_text(FAKE_SSH_ED25519_PUB + '\n', encoding='utf-8')
            age_pub = tmp / 'age.pub'
            age_pub.write_text(FAKE_AGE_PUB + '\n', encoding='utf-8')

            proc = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--reader-key', str(ssh_pub),
                    '--age-recipient-file', str(age_pub),
                    '--opt-dir', str(tmp / 'opt'),
                    '--srv-dir', str(tmp / 'srv'),
                    '--etc-dir', str(tmp / 'etc'),
                    '--ro-home', str(tmp / 'ro'),
                    '--python', sys.executable,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn('DRY-RUN/CHECK-ONLY complete', proc.stdout)

            # Reject /var/www path
            proc_www = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--python', sys.executable,
                    '--srv-dir', '/var/www/news.kwinweng.com/fav',
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_www.returncode, 0)
            self.assertIn('/var/www', proc_www.stderr)

            # Reject private key in age recipient file
            bad_age = tmp / 'bad-age.pub'
            bad_age.write_text(FAKE_AGE_SEC + '\n', encoding='utf-8')
            proc_sec = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--python', sys.executable,
                    '--age-recipient-file', str(bad_age),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_sec.returncode, 0)
            self.assertIn('private key detected', proc_sec.stderr)

            # Reject multi-line SSH key file (even without trailing newline)
            bad_ssh_multi = tmp / 'bad-ssh-multi.pub'
            bad_ssh_multi.write_text(f'{FAKE_SSH_ED25519_PUB}\n{FAKE_SSH_ED25519_PUB}', encoding='utf-8')
            proc_multi = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--python', sys.executable,
                    '--reader-key', str(bad_ssh_multi),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_multi.returncode, 0)

            # Reject SSH public key with injected forced options
            bad_ssh = tmp / 'bad-ssh.pub'
            bad_ssh.write_text(f'command="/bin/sh" {FAKE_SSH_ED25519_PUB}\n', encoding='utf-8')
            proc_ssh = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--python', sys.executable,
                    '--reader-key', str(bad_ssh),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_ssh.returncode, 0)

    def test_deploy_script_sha_release_atomic_switch_rollback_and_probe(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-l3-deploy-') as td:
            tmp = Path(td)
            opt_dir = tmp / 'opt'
            sha1 = '1' * 40
            sha2 = '2' * 40

            # Spin up a tiny loopback FavApplication to verify fav-do-deploy.sh live health probe
            seed = _build_synthetic_vault(tmp)
            app = seed['app']
            assert isinstance(app, FavApplication)
            db_path = seed['db_path']
            assert isinstance(db_path, Path)
            db_sha_before = hashlib.sha256(db_path.read_bytes()).hexdigest()

            srv = make_tcp_server(app, host='127.0.0.1', port=0)
            port = int(srv.server_address[1])
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                health_url = f'http://127.0.0.1:{port}/api/fav/v1/auth/status'
                p1 = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha1,
                        '--source', str(ROOT),
                        '--opt-dir', str(opt_dir),
                        '--tcp-health-url', health_url,
                        '--python', sys.executable,
                        '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
                self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha1}')

                p2 = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha2,
                        '--source', str(ROOT),
                        '--opt-dir', str(opt_dir),
                        '--tcp-health-url', health_url,
                        '--python', sys.executable,
                        '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
                self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha2}')

                # Rollback to sha1
                pr = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'rollback', sha1,
                        '--opt-dir', str(opt_dir),
                        '--tcp-health-url', health_url,
                        '--python', sys.executable,
                        '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(pr.returncode, 0, pr.stdout + pr.stderr)
                self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha1}')
                self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), db_sha_before)
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=5.0)

            # Reject bad SHA and /var/www opt-dir
            p_bad_sha = subprocess.run(
                ['bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy', '--sha', 'short', '--source', str(ROOT)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_bad_sha.returncode, 0)

            p_bad_dir = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                    '--sha', sha1, '--source', str(ROOT), '--opt-dir', '/var/www/fav', '--dry-run',
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_bad_dir.returncode, 0)

    def test_pull_script_offline_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-l3-pull-') as td:
            tmp = Path(td)
            # Refuse external /Volumes path
            p_vol = subprocess.run(
                [
                    'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                    '--skip-rsync', '--stage', '/Volumes/kwin_SSD/fav-stage',
                    '--state-file', str(tmp / 'state.json'),
                    '--python', sys.executable,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_vol.returncode, 0)
            self.assertIn('/Volumes', p_vol.stderr)

            # Refuse public health.json
            p_health = subprocess.run(
                [
                    'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                    '--skip-rsync', '--stage', str(tmp / 'stage'),
                    '--state-file', str(tmp / 'data' / 'health.json'),
                    '--python', sys.executable,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_health.returncode, 0)
            self.assertIn('health.json', p_health.stderr)

    def test_systemd_units_hardening_invariants(self) -> None:
        svc = (DEPLOY_DIR / 'shiguang-fav.service').read_text(encoding='utf-8')
        for required in (
            'User=sgfav',
            'SupplementaryGroups=www-data',
            'RuntimeDirectory=shiguang-fav',
            'RuntimeDirectoryMode=0750',
            'UMask=0007',
            'NoNewPrivileges=true',
            'PrivateTmp=true',
            'ProtectSystem=strict',
            'ProtectHome=true',
            'ReadOnlyPaths=/var/www',
            'ReadWritePaths=/srv/shiguang-fav /run/shiguang-fav',
            'RestrictAddressFamilies=AF_UNIX',
            'MemoryMax=192M',
            '/run/shiguang-fav/api.sock',
        ):
            self.assertIn(required, svc, f'shiguang-fav.service missing {required}')

        bk_svc = (DEPLOY_DIR / 'shiguang-fav-backup.service').read_text(encoding='utf-8')
        for required in (
            'User=sgfav',
            'Type=oneshot',
            'RestrictAddressFamilies=AF_UNIX',
            'ProtectSystem=strict',
            'fav_backup_do.py',
        ):
            self.assertIn(required, bk_svc, f'shiguang-fav-backup.service missing {required}')

        bk_timer = (DEPLOY_DIR / 'shiguang-fav-backup.timer').read_text(encoding='utf-8')
        self.assertIn('/30:00', bk_timer)
        self.assertIn('Unit=shiguang-fav-backup.service', bk_timer)

    def test_nginx_templates_invariants_and_no_secrets(self) -> None:
        headers_conf = (DEPLOY_DIR / 'nginx-shiguang-news-headers.conf.example').read_text(encoding='utf-8')
        for required in (
            'X-Frame-Options "SAMEORIGIN" always',
            'Referrer-Policy "strict-origin-when-cross-origin" always',
            'X-Robots-Tag "noindex, nofollow" always',
            'X-Content-Type-Options "nosniff" always',
            'frame-src https://www.youtube-nocookie.com',
            'Content-Security-Policy-Report-Only',
            'Content-Security-Policy ',
        ):
            self.assertIn(required, headers_conf, f'headers conf missing {required}')

        fav_conf = (DEPLOY_DIR / 'nginx-fav.conf.example').read_text(encoding='utf-8')
        for required in (
            'limit_req_zone',
            'location ^~ /api/fav/',
            'proxy_set_header X-Real-IP $remote_addr;',
            'proxy_set_header X-Forwarded-For "";',
            'http://unix:/run/shiguang-fav/api.sock:',
            'include /etc/nginx/snippets/shiguang-news-headers.conf;',
            'Cache-Control "private, no-store" always',
            'Pragma "no-cache" always',
            'Vary "Cookie" always',
            'Referrer-Policy "no-referrer" always',
            'client_max_body_size 6m;',
            'log_format shiguang_fav_sanitized',
        ):
            self.assertIn(required, fav_conf, f'nginx-fav.conf missing {required}')

        # Verify sanitized log_format does NOT log query strings, cookies, or request bodies
        log_fmt_block = fav_conf.split('log_format shiguang_fav_sanitized', 1)[1].split(';', 1)[0]
        for forbidden in ('$request_uri', '$args', '$query_string', '$http_cookie', '$request_body'):
            self.assertNotIn(forbidden, log_fmt_block, f'sanitized log_format must not contain {forbidden}')

        # No hardcoded secrets or keys in any L3 template
        for path in (
            DEPLOY_DIR / 'nginx-shiguang-news-headers.conf.example',
            DEPLOY_DIR / 'nginx-fav.conf.example',
            DEPLOY_DIR / 'fav-do-setup.sh',
            DEPLOY_DIR / 'fav-do-deploy.sh',
            DEPLOY_DIR / 'fav-backup-pull.launchd.plist.example',
            DOCS_DIR / 'fav-recovery-runbook.md',
        ):
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('AGE-SECRET-KEY-1', text, f'secret key literal found in {path}')
            self.assertNotIn('BEGIN OPENSSH PRIVATE KEY', text, f'private key literal found in {path}')

    def test_launchd_plist_valid_and_internal_disk_only(self) -> None:
        plist_path = DEPLOY_DIR / 'fav-backup-pull.launchd.plist.example'
        raw = plist_path.read_bytes()
        data = plistlib.loads(raw)
        self.assertEqual(data['Label'], 'local.shiguang.fav-backup-pull')
        self.assertEqual(data['UserName'], 'kwin')
        intervals = data['StartCalendarInterval']
        self.assertEqual(sorted(item['Minute'] for item in intervals), [12, 42])
        # Ensure active plist values contain NO /Volumes/ path
        rendered_values = json.dumps(data)
        self.assertNotIn('/Volumes/', rendered_values)
        self.assertNotIn('health.json', rendered_values)

    def test_python_310_compatibility_and_stdlib_only_audit(self) -> None:
        py_files = (
            TOOLS_DIR / 'fav_backup_do.py',
            TOOLS_DIR / 'fav_backup_check.py',
            TOOLS_DIR / 'verify_fav_restore.py',
        )
        stdlib = sys.stdlib_module_names
        for path in py_files:
            src = path.read_text(encoding='utf-8')
            tree = ast.parse(src, filename=str(path))
            # Check no Python 3.11+ exclusive APIs
            for forbidden in ('datetime.UTC', 'StrEnum', 'tomllib', 'ExceptionGroup'):
                self.assertNotIn(forbidden, src, f'Python 3.11+ API {forbidden} found in {path}')
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        self.assertIn(top, stdlib | {'rebang'}, f'non-stdlib import {top} in {path}')
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split('.')[0]
                    self.assertIn(top, stdlib | {'rebang'}, f'non-stdlib import {top} in {path}')


if __name__ == '__main__':
    unittest.main()
