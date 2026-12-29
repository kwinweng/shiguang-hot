"""Offline unit, red-team, and empty-environment restore drill tests for item:925 L3 ops assets.

100% offline, zero network calls, zero real keys, zero touches to DO/Mini/production.
Covers:
- tools/fav_backup_do.py (initial backup, no-change heartbeat, 3-file rotation, disk-low refusal + cleanup,
  B3 SIGTERM/SIGKILL/stale orphan cleanup and concurrent flock safety)
- tools/fav_backup_check.py (7d+4w cross-month/year rotation, 1-byte tamper, >3h heartbeat/lag/disk alerts, health.json guard)
- tools/verify_fav_restore.py (end-to-end synthetic DB backup -> decrypt -> wipe sessions -> reset password -> HTTP & ZIP drill,
  B5 negative tests for missing 1 image, missing all images, blanked Markdown body, and missing bilingual orig)
- deploy/fav-do-setup.sh, deploy/fav-do-deploy.sh, tools/fav_backup_pull.sh, tools/fav_server_entry.py:
  B1 real systemd ExecStart & runbook init-db/passwd execution from unrelated cwd,
  B2 socket/dir group & mode verification preventing root from masking nginx 502,
  B4 git HEAD/clean-worktree SHA binding, tarball --source-sha256, RELEASE_MANIFEST.sha256 tamper rejection,
  N2 unreadable SSH key still recording alert state, N4 auto-rollback on failed probe,
  systemd units, nginx templates, launchd plist, and Python 3.10 stdlib AST audit.
"""
from __future__ import annotations

import ast
import fcntl
import grp
import hashlib
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import rebang.fav_server.http_app as fav_http_app
from rebang.fav_server import (
    FavApplication,
    FavConfig,
    make_tcp_server,
    make_unix_server,
    write_owner_file,
)
from rebang.fav_server.export_zip import stream_export_zip
from tools import fav_backup_check, fav_backup_do, verify_fav_restore

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'fav_synthetic'
DEPLOY_DIR = ROOT / 'deploy'
TOOLS_DIR = ROOT / 'tools'
DOCS_DIR = ROOT / 'docs'

# Synthetic test-only bech32-shaped public key (NOT a real key)
FAKE_AGE_PUB = 'age1' + ('q' * 58)
FAKE_AGE_SEC = 'AGE-SECRET-KEY-1' + ('Q' * 58)
FAKE_AGE_PQ_PUB = 'age1pq1' + ('q' * 1952)
FAKE_AGE_PQ_SEC = 'AGE-SECRET-KEY-PQ-1' + ('Q' * 58)
FAKE_SSH_ED25519_PUB = 'ssh-ed25519 ' + ('A' * 68) + ' test-mini@example.test'


def _extract_age_public_key(output: str) -> str:
    """Extract an age public key from age-keygen stdout/stderr regardless of label casing."""
    for raw_line in output.splitlines():
        match = re.search(r'public key:\s*(\S+)', raw_line, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    raise ValueError(f'no public key line found in age-keygen output: {output!r}')


def _age_keygen_classic_cmd(keygen_path: str, output_path: Path) -> list[str]:
    """Return an age-keygen command that generates a classic X25519 key (matching DO age 1.0.0)."""
    help_proc = subprocess.run([keygen_path, '--help'], capture_output=True, text=True, check=False)
    help_text = (help_proc.stdout or '') + '\n' + (help_proc.stderr or '')
    if '-pq=false' in help_text:
        return [keygen_path, '-pq=false', '-o', str(output_path)]
    return [keygen_path, '-o', str(output_path)]


def _write_mock_age_bin(
    directory: Path,
    *,
    fail_encrypt: bool = False,
    ready_marker: Path | None = None,
    sleep_seconds: float = 0.0,
) -> Path:
    """Create an executable mock `age` CLI supporting `-r <pub> -o <out> <in>` and `-d -i <id> -o <out> <in>`."""
    suffix = 'fail' if fail_encrypt else ('slow' if sleep_seconds > 0 else 'ok')
    script = directory / f'mock-age-{suffix}'
    marker_str = str(ready_marker) if ready_marker is not None else ''
    code = f"""#!{sys.executable}
import hashlib
import hmac
import sys
import time
from pathlib import Path

MAGIC = b'MOCK-AGE-V1\\n'
FAIL_ENCRYPT = {fail_encrypt!r}
READY_MARKER = {marker_str!r}
SLEEP_SECONDS = {sleep_seconds!r}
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
    out = bytearray(len(cipher))
    for idx, b in enumerate(cipher):
        out[idx] = b ^ key[idx % len(key)]
    out_file.write_bytes(bytes(out))
    raise SystemExit(0)

if READY_MARKER:
    Path(READY_MARKER).write_text('ready', encoding='utf-8')
if SLEEP_SECONDS > 0:
    time.sleep(SLEEP_SECONDS)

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


def _make_temp_git_release_repo(base_dir: Path) -> tuple[Path, str, str, Path, str]:
    """Create a real temporary git repo containing current L1/L3 files with two committed SHAs + a tarball."""
    repo_dir = base_dir / 'git-src'
    (repo_dir / 'rebang').mkdir(parents=True)
    (repo_dir / 'tools').mkdir(parents=True)
    if (ROOT / 'rebang' / '__init__.py').is_file():
        shutil.copy2(ROOT / 'rebang' / '__init__.py', repo_dir / 'rebang' / '__init__.py')
    else:
        (repo_dir / 'rebang' / '__init__.py').write_text('', encoding='utf-8')
    shutil.copytree(
        ROOT / 'rebang' / 'fav_server',
        repo_dir / 'rebang' / 'fav_server',
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'),
    )
    for name in ('fav_server_entry.py', 'fav_backup_do.py', 'verify_fav_restore.py'):
        shutil.copy2(TOOLS_DIR / name, repo_dir / 'tools' / name)

    env = dict(os.environ)
    env.update({
        'GIT_AUTHOR_NAME': 'Test Bot',
        'GIT_AUTHOR_EMAIL': 'test@example.test',
        'GIT_COMMITTER_NAME': 'Test Bot',
        'GIT_COMMITTER_EMAIL': 'test@example.test',
    })
    subprocess.run(['git', 'init', '-q'], cwd=repo_dir, env=env, check=True)
    subprocess.run(['git', 'add', '.'], cwd=repo_dir, env=env, check=True)
    subprocess.run(['git', 'commit', '-q', '-m', 'release 1'], cwd=repo_dir, env=env, check=True)
    sha1 = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo_dir, text=True).strip()

    # Commit 2: benign comment bump for distinct SHA
    bk_file = repo_dir / 'tools' / 'fav_backup_do.py'
    bk_file.write_text(bk_file.read_text(encoding='utf-8') + '\n# release 2 marker\n', encoding='utf-8')
    subprocess.run(['git', 'add', 'tools/fav_backup_do.py'], cwd=repo_dir, env=env, check=True)
    subprocess.run(['git', 'commit', '-q', '-m', 'release 2'], cwd=repo_dir, env=env, check=True)
    sha2 = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo_dir, text=True).strip()

    tarball = base_dir / f'shiguang-hot-{sha2}.tar.gz'
    subprocess.run(
        ['git', 'archive', '--format=tar.gz', f'--prefix=shiguang-hot-{sha2}/', '-o', str(tarball), sha2],
        cwd=repo_dir,
        check=True,
    )
    tarball_sha256 = hashlib.sha256(tarball.read_bytes()).hexdigest()

    # Check out sha1 as clean HEAD for git-dir deploy tests
    subprocess.run(['git', 'checkout', '-q', sha1], cwd=repo_dir, check=True)
    return repo_dir, sha1, sha2, tarball, tarball_sha256


def _parse_systemd_execstart(unit_path: Path) -> list[str]:
    """Parse the real ExecStart= command (joining trailing backslashes) from a systemd unit file."""
    lines = unit_path.read_text(encoding='utf-8').splitlines()
    collecting = False
    parts: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not collecting:
            if stripped.startswith('ExecStart='):
                val = stripped[len('ExecStart='):].strip()
                if val.endswith('\\'):
                    parts.append(val[:-1].strip())
                    collecting = True
                else:
                    parts.append(val)
                    break
        else:
            if stripped.endswith('\\'):
                parts.append(stripped[:-1].strip())
            else:
                parts.append(stripped)
                break
    return shlex.split(' '.join(parts))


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

    def _list_plain_orphans(self) -> list[Path]:
        found: list[Path] = []
        found.extend(self.db_path.parent.glob('.fav-backup-plain-*'))
        staging = self.db_path.parent / fav_backup_do.PLAIN_STAGING_DIR_NAME
        if staging.is_dir():
            found.extend(staging.iterdir())
        return found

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

        conn = sqlite3.connect(str(self.db_path))
        try:
            meta = dict(conn.execute('SELECT key, value FROM schema_meta').fetchall())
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

        self.assertEqual(list(self.backups_dir.glob('.*.tmp')), [])
        self.assertEqual(self._list_plain_orphans(), [])

    def test_insufficient_disk_refuses_backup_and_cleans_temps(self) -> None:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        stale_tmp = self.backups_dir / '.fav-stale.tmp'
        stale_tmp.write_bytes(b'stale')
        db_size = self.db_path.stat().st_size
        reserve = int(2.5 * 1024 * 1024 * 1024)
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
        self.assertEqual(self._list_plain_orphans(), [])
        self.assertEqual(list(self.backups_dir.glob('.*.tmp')), [])

        with self.assertRaises(ValueError):
            fav_backup_do.run_do_backup(
                db_path=self.db_path,
                backups_dir=Path('/var/www/news.kwinweng.com/backups'),
                recipient_file=self.recipient_file,
            )

    def test_rejects_pq_recipient_and_pq_private_key_for_do_age_1_0_compat(self) -> None:
        pq_pub_file = self.tmp / 'pq-recipient.pub'
        pq_pub_file.write_text(f'{FAKE_AGE_PQ_PUB}\n', encoding='utf-8')
        rc_pub, st_pub = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=pq_pub_file,
            static_reserve_bytes=0,
            age_bin=str(self.mock_age),
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc_pub, 1)
        self.assertFalse(st_pub['ok'])
        self.assertIn('invalid age public recipient format', str(st_pub['error']))

        pq_sec_file = self.tmp / 'pq-secret.key'
        pq_sec_file.write_text(f'# public key: {FAKE_AGE_PQ_PUB}\n{FAKE_AGE_PQ_SEC}\n', encoding='utf-8')
        rc_sec, st_sec = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=pq_sec_file,
            static_reserve_bytes=0,
            age_bin=str(self.mock_age),
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc_sec, 1)
        self.assertFalse(st_sec['ok'])
        self.assertIn('AGE-SECRET-KEY-', str(st_sec['error']))

    def test_b3_cleans_preexisting_orphans_on_normal_run_and_respects_active_lock(self) -> None:
        # 1. Pre-seed all three orphan classes (staging dir, legacy plain dir, backups .tmp)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        staging_orphan = self.db_path.parent / fav_backup_do.PLAIN_STAGING_DIR_NAME / 'run-crashed'
        staging_orphan.mkdir(parents=True)
        (staging_orphan / 'favorites.sqlite3').write_bytes(b'orphan-plain-1')
        legacy_orphan = self.db_path.parent / '.fav-backup-plain-legacy'
        legacy_orphan.mkdir(parents=True)
        (legacy_orphan / 'favorites.sqlite3').write_bytes(b'orphan-plain-2')
        bak_tmp = self.backups_dir / '.fav-crashed.tmp'
        bak_tmp.write_bytes(b'orphan-age-tmp')

        rc, st = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=self.recipient_file,
            static_reserve_bytes=0,
            age_bin=str(self.mock_age),
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc, 0, st)
        self.assertEqual(self._list_plain_orphans(), [])
        self.assertEqual(list(self.backups_dir.glob('.*.tmp')), [])

        # 2. While another process holds .fav-backup.lock, a concurrent run MUST NOT delete its staging dir
        lock_path = self.db_path.parent / '.fav-backup.lock'
        active_dir = self.db_path.parent / fav_backup_do.PLAIN_STAGING_DIR_NAME / 'run-active'
        active_dir.mkdir(parents=True, exist_ok=True)
        active_plain = active_dir / 'favorites.sqlite3'
        active_plain.write_bytes(b'in-flight-backup')

        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc_busy, st_busy = fav_backup_do.run_do_backup(
                db_path=self.db_path,
                backups_dir=self.backups_dir,
                recipient_file=self.recipient_file,
                static_reserve_bytes=0,
                age_bin=str(self.mock_age),
                free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
            )
            self.assertEqual(rc_busy, 4)
            self.assertEqual(st_busy['error'], 'backup_already_running')
            self.assertTrue(active_plain.is_file())
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def test_b3_sigterm_cleans_immediately_and_sigkill_orphan_cleaned_next_run(self) -> None:
        # 1. SIGTERM during age encryption -> signal handler runs finally and leaves zero plaintext orphans
        marker_term = self.tmp / 'term-ready'
        slow_age_term = _write_mock_age_bin(self.tmp, ready_marker=marker_term, sleep_seconds=15.0)
        proc_term = subprocess.Popen(
            [
                sys.executable, '-I', str(TOOLS_DIR / 'fav_backup_do.py'),
                '--db-path', str(self.db_path),
                '--backups-dir', str(self.backups_dir),
                '--recipient-file', str(self.recipient_file),
                '--static-reserve-bytes', '0',
                '--age-bin', str(slow_age_term),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 10.0
            while not marker_term.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker_term.exists(), 'mock-age never reached encryption phase for SIGTERM test')
            proc_term.send_signal(signal.SIGTERM)
            rc_term = proc_term.wait(timeout=10.0)
        finally:
            if proc_term.poll() is None:
                proc_term.kill()
                proc_term.wait(timeout=5.0)
            if proc_term.stdout:
                proc_term.stdout.close()
            if proc_term.stderr:
                proc_term.stderr.close()

        self.assertEqual(rc_term, 143)
        self.assertEqual(self._list_plain_orphans(), [])
        self.assertEqual(list(self.backups_dir.glob('.*.tmp')), [])

        # 2. SIGKILL during age encryption -> leaves orphan plaintext DB -> next run purges it cleanly
        marker_kill = self.tmp / 'kill-ready'
        slow_age_kill = _write_mock_age_bin(self.tmp, ready_marker=marker_kill, sleep_seconds=15.0)
        proc_kill = subprocess.Popen(
            [
                sys.executable, '-I', str(TOOLS_DIR / 'fav_backup_do.py'),
                '--db-path', str(self.db_path),
                '--backups-dir', str(self.backups_dir),
                '--recipient-file', str(self.recipient_file),
                '--static-reserve-bytes', '0',
                '--age-bin', str(slow_age_kill),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 10.0
            while not marker_kill.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker_kill.exists(), 'mock-age never reached encryption phase for SIGKILL test')
            proc_kill.kill()
            proc_kill.wait(timeout=10.0)
        finally:
            if proc_kill.stdout:
                proc_kill.stdout.close()
            if proc_kill.stderr:
                proc_kill.stderr.close()

        # Orphan plaintext dir exists right after SIGKILL
        self.assertTrue(len(self._list_plain_orphans()) >= 1)

        # Next normal run sweeps all orphans and succeeds cleanly
        rc_recover, st_recover = fav_backup_do.run_do_backup(
            db_path=self.db_path,
            backups_dir=self.backups_dir,
            recipient_file=self.recipient_file,
            static_reserve_bytes=0,
            age_bin=str(self.mock_age),
            free_bytes_fn=lambda _p: 10 * 1024 * 1024 * 1024,
        )
        self.assertEqual(rc_recover, 0, st_recover)
        self.assertTrue(st_recover['backup_created'])
        self.assertEqual(self._list_plain_orphans(), [])
        self.assertEqual(list(self.backups_dir.glob('.*.tmp')), [])


def _internal_disk_temp_base() -> str | None:
    """为明确要求验证 Mini 内置盘约束（拒绝 /Volumes）的测试提供内置盘用户私有临时目录。"""
    cur_tmp = Path(os.path.realpath(tempfile.gettempdir()))
    if len(cur_tmp.parts) >= 2 and cur_tmp.parts[0] == '/' and cur_tmp.parts[1] == 'Volumes':
        if sys.platform == 'darwin':
            raw = subprocess.check_output(['getconf', 'DARWIN_USER_TEMP_DIR'], text=True, timeout=5).strip()
            if raw:
                resolved = Path(os.path.realpath(raw))
                if resolved.is_dir() and not (len(resolved.parts) >= 2 and resolved.parts[1] == 'Volumes'):
                    return str(resolved)
    return None


class TestFavMiniCheckAndRotation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_obj = tempfile.TemporaryDirectory(prefix='sgfav-l3-mini-', dir=_internal_disk_temp_base())
        self.tmp = Path(self._tmp_obj.name)
        self.stage = self.tmp / 'stage'
        self.stage.mkdir(parents=True)
        self.state_file = self.tmp / 'state' / 'fav-backup-ops-status.json'

    def tearDown(self) -> None:
        self._tmp_obj.cleanup()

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
        now_dt = datetime(2027, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
        rev = 1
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

        retained_files = report['retained_files']
        self.assertEqual(len(retained_files), 11)
        retained_dates = sorted(
            datetime.strptime(n.split('-')[1], '%Y%m%dT%H%M%SZ').strftime('%Y-%m-%dT%H:%M')
            for n in retained_files
        )
        expected_dates = [
            '2026-12-13T20:00',
            '2026-12-20T20:00',
            '2026-12-27T20:00',
            '2027-01-03T20:00',
            '2027-01-04T20:00',
            '2027-01-05T20:00',
            '2027-01-06T20:00',
            '2027-01-07T20:00',
            '2027-01-08T20:00',
            '2027-01-09T20:00',
            '2027-01-10T20:00',
        ]
        self.assertEqual(retained_dates, expected_dates)
        on_disk = sorted(p.name for p in self.stage.glob('fav-*.sqlite3.age'))
        self.assertEqual(on_disk, sorted(retained_files))

    def test_tampered_1_byte_detected_by_sha256(self) -> None:
        now_dt = datetime(2027, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
        age_path = self._add_backup(now_dt - timedelta(minutes=15), rev=5)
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

        # Tamper 1 byte in a copy -> restore verifier MUST fail immediately at SHA-256 stage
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

        # Full empty-environment restore drill over Unix Domain Socket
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
        self.assertEqual(hc['export_media_expected'], 5)

        # Source DB & encrypted backup were NOT modified
        self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), src_db_sha_before)
        self.assertEqual(hashlib.sha256(backup_age.read_bytes()).hexdigest(), backup_age_sha_before)

        # CLI entrypoint with --report-out over TCP transport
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

    def test_b5_restore_verifier_detects_missing_images_blanked_body_and_missing_orig(self) -> None:
        db_path = self.seed['db_path']
        assert isinstance(db_path, Path)
        s1_fav_id = str(self.seed['s1_fav_id'])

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

        def _make_mutated_exporter(mode: str):
            def _mutated_stream(db, target, *, now_ts: float) -> int:
                buf = io.BytesIO()
                stream_export_zip(db, buf, now_ts=now_ts)
                buf.seek(0)
                out_buf = io.BytesIO()
                with zipfile.ZipFile(buf, 'r') as zin, zipfile.ZipFile(out_buf, 'w', zipfile.ZIP_DEFLATED) as zout:
                    dropped_one = False
                    for info in zin.infolist():
                        data = zin.read(info.filename)
                        if mode == 'drop_one_media' and info.filename.startswith('media/') and not dropped_one:
                            dropped_one = True
                            continue
                        if mode == 'drop_all_media' and info.filename.startswith('media/'):
                            continue
                        if mode == 'blank_markdown' and info.filename.startswith('markdown/'):
                            data = b'# x\n'
                        if mode == 'drop_orig' and info.filename == f'markdown/{s1_fav_id}.md':
                            text = data.decode('utf-8')
                            data = text.split('## 原文', 1)[0].encode('utf-8')
                        zout.writestr(info.filename, data)
                raw_out = out_buf.getvalue()
                target.write(raw_out)
                target.flush()
                return len(raw_out)
            return _mutated_stream

        for mode, expected_err_substr in (
            ('drop_one_media', 'missing expected media'),
            ('drop_all_media', 'missing expected media'),
            ('blank_markdown', 'export Markdown'),
            ('drop_orig', 'missing orig heading'),
        ):
            with self.subTest(mutation=mode):
                with mock.patch.object(fav_http_app, 'stream_export_zip', side_effect=_make_mutated_exporter(mode)):
                    rc, rep = verify_fav_restore.verify_fav_restore(
                        backup_age=backup_age,
                        identity_file=self.identity_file,
                        age_bin=str(self.mock_age),
                        transport='tcp',
                    )
                self.assertNotEqual(rc, 0, f'mode={mode} unexpectedly passed: {rep}')
                self.assertFalse(rep['ok'])
                self.assertFalse(rep['http_checks'].get('export_zip_ok'))
                self.assertTrue(
                    any(expected_err_substr in err for err in rep['errors']),
                    f'expected {expected_err_substr!r} in {rep["errors"]}',
                )

    def test_age_keygen_output_parsing_and_pq_flag_detection(self) -> None:
        self.assertEqual(
            _extract_age_public_key(f'Public key: {FAKE_AGE_PUB}\n'),
            FAKE_AGE_PUB,
        )
        self.assertEqual(
            _extract_age_public_key(f'# created: 2026-12-28T00:00:00Z\r\n# public key: {FAKE_AGE_PUB}\r\n'),
            FAKE_AGE_PUB,
        )
        self.assertEqual(
            _extract_age_public_key(f'  PUBLIC KEY:   {FAKE_AGE_PUB}  \n'),
            FAKE_AGE_PUB,
        )
        self.assertEqual(
            _extract_age_public_key(f'age-keygen: warning: notice\n[10:00:00] Public key:\t{FAKE_AGE_PUB}\n'),
            FAKE_AGE_PUB,
        )
        self.assertEqual(
            _extract_age_public_key(f'Public key:   \nPublic key: {FAKE_AGE_PQ_PUB}\n'),
            FAKE_AGE_PQ_PUB,
        )
        with self.assertRaises(ValueError):
            _extract_age_public_key('Public key:   \n')
        with self.assertRaises(ValueError):
            _extract_age_public_key('no key here\n')

        out_path = self.tmp / 'key.txt'
        with mock.patch.object(
            subprocess,
            'run',
            return_value=subprocess.CompletedProcess(['age-keygen', '--help'], 0, 'Usage:\n  age-keygen [-pq=false] [-o OUTPUT]\n', ''),
        ):
            self.assertEqual(
                _age_keygen_classic_cmd('/usr/local/bin/age-keygen', out_path),
                ['/usr/local/bin/age-keygen', '-pq=false', '-o', str(out_path)],
            )
        with mock.patch.object(
            subprocess,
            'run',
            return_value=subprocess.CompletedProcess(['age-keygen', '--help'], 2, '', 'Usage:\n  age-keygen [-pq=false] [-o OUTPUT]\n'),
        ):
            self.assertEqual(
                _age_keygen_classic_cmd('/usr/local/bin/age-keygen', out_path),
                ['/usr/local/bin/age-keygen', '-pq=false', '-o', str(out_path)],
            )
        with mock.patch.object(
            subprocess,
            'run',
            return_value=subprocess.CompletedProcess(['age-keygen', '--help'], 0, 'Usage:\n  age-keygen [-o OUTPUT]\n', ''),
        ):
            self.assertEqual(
                _age_keygen_classic_cmd('/usr/bin/age-keygen', out_path),
                ['/usr/bin/age-keygen', '-o', str(out_path)],
            )

    def test_real_age_roundtrip_if_installed(self) -> None:
        age_path = shutil.which('age')
        keygen_path = shutil.which('age-keygen')
        if not age_path or not keygen_path:
            return
        real_id = self.tmp / 'real-age.key'
        real_pub = self.tmp / 'real-age.pub'
        keygen_cmd = _age_keygen_classic_cmd(keygen_path, real_id)
        kg = subprocess.run(keygen_cmd, capture_output=True, text=True, check=True)
        pub_line = _extract_age_public_key(kg.stderr + '\n' + kg.stdout)
        self.assertRegex(pub_line, fav_backup_do.AGE_RECIPIENT_RE)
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

        # If age-keygen supports -pq=false (v1.4.0+), also verify its default PQ keypair is rejected by DO backup guards
        if '-pq=false' in keygen_cmd:
            pq_id = self.tmp / 'real-pq.key'
            pq_pub = self.tmp / 'real-pq.pub'
            kg_pq = subprocess.run([keygen_path, '-o', str(pq_id)], capture_output=True, text=True, check=True)
            os.chmod(pq_id, 0o600)
            pq_pub_line = _extract_age_public_key(kg_pq.stderr + '\n' + kg_pq.stdout)
            self.assertTrue(pq_pub_line.startswith('age1pq1'), pq_pub_line[:32])
            pq_pub.write_text(pq_pub_line + '\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'invalid age public recipient format'):
                fav_backup_do.load_age_recipients(pq_pub)
            with self.assertRaisesRegex(ValueError, 'AGE-SECRET-KEY-'):
                fav_backup_do.load_age_recipients(pq_id)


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

            pq_age_pub = tmp / 'pq-age.pub'
            pq_age_pub.write_text(FAKE_AGE_PQ_PUB + '\n', encoding='utf-8')
            proc_pq_pub = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--python', sys.executable,
                    '--age-recipient-file', str(pq_age_pub),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_pq_pub.returncode, 0)
            self.assertIn('invalid age public recipient', proc_pq_pub.stderr)

            pq_age_sec = tmp / 'pq-age.key'
            pq_age_sec.write_text(FAKE_AGE_PQ_SEC + '\n', encoding='utf-8')
            proc_pq_sec = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--python', sys.executable,
                    '--age-recipient-file', str(pq_age_sec),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_pq_sec.returncode, 0)
            self.assertIn('private key detected', proc_pq_sec.stderr)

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

    def test_b1_systemd_execstart_and_runbook_cli_from_unrelated_cwd(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-b1-') as td:
            tmp = Path(td)
            repo_dir, sha1, _sha2, _tb, _tb_sha = _make_temp_git_release_repo(tmp)
            opt_dir = tmp / 'opt'
            unrelated_cwd = tmp / 'unrelated-cwd'
            unrelated_cwd.mkdir()

            p_dep = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                    '--sha', sha1,
                    '--source', str(repo_dir),
                    '--opt-dir', str(opt_dir),
                    '--python', sys.executable,
                    '--skip-systemctl', '--skip-healthcheck', '--allow-non-root',
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_dep.returncode, 0, p_dep.stdout + p_dep.stderr)
            current_dir = opt_dir / 'current'
            entry_script = current_dir / 'tools' / 'fav_server_entry.py'

            db_dir = tmp / 'srv' / 'db'
            auth_dir = tmp / 'srv' / 'auth'
            db_dir.mkdir(parents=True, mode=0o700)
            auth_dir.mkdir(parents=True, mode=0o700)
            os.chmod(db_dir, 0o700)
            os.chmod(auth_dir, 0o700)
            db_path = db_dir / 'favorites.sqlite3'
            auth_path = auth_dir / 'owner.json'

            # 1. Run exact runbook `init-db` and `passwd` commands with `-I` from unrelated cwd
            p_init = subprocess.run(
                [
                    sys.executable, '-I', str(entry_script), 'init-db',
                    '--db-path', str(db_path),
                    '--auth-path', str(auth_path),
                    '--site-root', str(FIXTURE_DIR / 'site_live'),
                ],
                cwd=unrelated_cwd,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_init.returncode, 0, p_init.stdout + p_init.stderr)

            p_pw = subprocess.run(
                [
                    sys.executable, '-I', str(entry_script), 'passwd',
                    '--auth-path', str(auth_path),
                    '--db-path', str(db_path),
                    '--password-stdin',
                    '--iterations', '10000',
                ],
                cwd=unrelated_cwd,
                input='runbook-test-password-925\n',
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_pw.returncode, 0, p_pw.stdout + p_pw.stderr)

            # 2. Parse REAL ExecStart from deploy/shiguang-fav.service (keeping `-I` intact!)
            run_dir = tmp / 'run'
            run_dir.mkdir(mode=0o750)
            os.chmod(run_dir, 0o750)
            os.chown(run_dir, -1, os.getegid())
            sock_path = run_dir / 'a.sock'
            short_sock_dir: Path | None = None
            if len(str(sock_path).encode('utf-8')) >= 96:
                short_sock_dir = Path(tempfile.mkdtemp(prefix='sgb1-', dir='/tmp'))
                os.chmod(short_sock_dir, 0o750)
                os.chown(short_sock_dir, -1, os.getegid())
                sock_path = short_sock_dir / 'a.sock'

            raw_cmd = _parse_systemd_execstart(DEPLOY_DIR / 'shiguang-fav.service')
            self.assertIn('-I', raw_cmd)
            replacements = {
                '/usr/bin/python3': sys.executable,
                '/opt/shiguang-fav/current/tools/fav_server_entry.py': str(entry_script),
                '/run/shiguang-fav/api.sock': str(sock_path),
                '/srv/shiguang-fav/db/favorites.sqlite3': str(db_path),
                '/srv/shiguang-fav/auth/owner.json': str(auth_path),
                '/var/www/news.kwinweng.com': str(FIXTURE_DIR / 'site_live'),
                '/var/www/news.kwinweng.com.news-sync-previous': str(FIXTURE_DIR / 'site_prev'),
            }
            cmd = [replacements.get(tok, tok) for tok in raw_cmd]

            srv_proc = subprocess.Popen(
                cmd,
                cwd=unrelated_cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                cur_group = grp.getgrgid(os.getegid()).gr_name
                p_probe = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'status',
                        '--opt-dir', str(opt_dir),
                        '--socket', str(sock_path),
                        '--expected-socket-group', cur_group,
                        '--python', sys.executable,
                        '--allow-non-root',
                    ],
                    cwd=unrelated_cwd,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(p_probe.returncode, 0, p_probe.stdout + p_probe.stderr)
                self.assertIn('health ok', p_probe.stdout)
                self.assertIn('authenticated=False', p_probe.stdout)
            finally:
                srv_proc.terminate()
                try:
                    srv_proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    srv_proc.kill()
                    srv_proc.wait(timeout=5.0)
                if srv_proc.stdout:
                    srv_proc.stdout.close()
                if srv_proc.stderr:
                    srv_proc.stderr.close()
                if short_sock_dir is not None:
                    shutil.rmtree(short_sock_dir, ignore_errors=True)

            # 3. Also verify shiguang-fav-backup.service ExecStart runs cleanly with `-I` from unrelated cwd
            mock_age = _write_mock_age_bin(tmp)
            recip = tmp / 'recip.pub'
            recip.write_text(FAKE_AGE_PUB + '\n', encoding='utf-8')
            bak_dir = tmp / 'srv' / 'backups'
            raw_bk_cmd = _parse_systemd_execstart(DEPLOY_DIR / 'shiguang-fav-backup.service')
            bk_repl = {
                '/usr/bin/python3': sys.executable,
                '/opt/shiguang-fav/current/tools/fav_backup_do.py': str(current_dir / 'tools' / 'fav_backup_do.py'),
                '/srv/shiguang-fav/db/favorites.sqlite3': str(db_path),
                '/srv/shiguang-fav/backups': str(bak_dir),
                '/etc/shiguang-fav/backup-recipient.pub': str(recip),
            }
            bk_cmd = [bk_repl.get(tok, tok) for tok in raw_bk_cmd] + ['--static-reserve-bytes', '0', '--age-bin', str(mock_age)]
            p_bk = subprocess.run(bk_cmd, cwd=unrelated_cwd, capture_output=True, text=True, check=False)
            self.assertEqual(p_bk.returncode, 0, p_bk.stdout + p_bk.stderr)

    def test_b2_deploy_probe_enforces_socket_permissions_and_group(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-b2-') as td:
            tmp = Path(td)
            seed = _build_synthetic_vault(tmp)
            app = seed['app']
            assert isinstance(app, FavApplication)

            sock_dir = Path(tempfile.mkdtemp(prefix='sgb2-', dir='/tmp'))
            os.chmod(sock_dir, 0o750)
            os.chown(sock_dir, -1, os.getegid())
            sock_path = sock_dir / 'a.sock'
            srv = make_unix_server(app, sock_path)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                cur_gid = os.getegid()
                cur_group = grp.getgrgid(cur_gid).gr_name

                # Valid 0750 dir + 0660 socket + matching group -> PASS
                p_ok = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'status',
                        '--opt-dir', str(tmp / 'opt'),
                        '--socket', str(sock_path),
                        '--expected-socket-group', cur_group,
                        '--python', sys.executable,
                        '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)

                # Socket mode 0600 (blocks group rw -> nginx 502) -> MUST FAIL
                os.chmod(sock_path, 0o600)
                p_bad_sock = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'status',
                        '--opt-dir', str(tmp / 'opt'),
                        '--socket', str(sock_path),
                        '--expected-socket-group', cur_group,
                        '--health-timeout', '1',
                        '--python', sys.executable,
                        '--allow-non-root',
                    ],
                    env={**os.environ},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(p_bad_sock.returncode, 0)
                self.assertIn('nginx would 502', p_bad_sock.stderr)
                os.chmod(sock_path, 0o660)

                # Dir mode 0700 (blocks group traverse -> nginx 502) -> MUST FAIL
                os.chmod(sock_dir, 0o700)
                p_bad_dir = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'status',
                        '--opt-dir', str(tmp / 'opt'),
                        '--socket', str(sock_path),
                        '--expected-socket-group', cur_group,
                        '--health-timeout', '1',
                        '--python', sys.executable,
                        '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(p_bad_dir.returncode, 0)
                self.assertIn('nginx would 502', p_bad_dir.stderr)
                os.chmod(sock_dir, 0o750)

                # Wrong expected group -> MUST FAIL
                other_group = next(
                    (g.gr_name for g in grp.getgrall() if g.gr_gid != cur_gid and g.gr_name in ('wheel', 'nogroup', 'nobody', 'daemon', 'bin')),
                    None,
                )
                if other_group is not None:
                    p_bad_grp = subprocess.run(
                        [
                            'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'status',
                            '--opt-dir', str(tmp / 'opt'),
                            '--socket', str(sock_path),
                            '--expected-socket-group', other_group,
                            '--health-timeout', '1',
                            '--python', sys.executable,
                            '--allow-non-root',
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(p_bad_grp.returncode, 0)
                    self.assertIn('nginx would 502', p_bad_grp.stderr)
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=5.0)
                shutil.rmtree(sock_dir, ignore_errors=True)

    def test_b4_deploy_sha_binding_tarball_sha256_manifest_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-b4-') as td:
            tmp = Path(td)
            opt_dir = tmp / 'opt'
            repo_dir, sha1, sha2, tarball, tarball_sha256 = _make_temp_git_release_repo(tmp)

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

                # 1. Clean git repo deploy of sha1 -> SUCCEEDS
                p1 = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha1,
                        '--source', str(repo_dir),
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
                self.assertTrue((opt_dir / 'releases' / sha1 / 'RELEASE_MANIFEST.sha256').is_file())

                # 2. Negative: --sha != HEAD -> REFUSED, current unchanged
                p_wrong_sha = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha2,
                        '--source', str(repo_dir),
                        '--opt-dir', str(opt_dir),
                        '--tcp-health-url', health_url,
                        '--python', sys.executable,
                        '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(p_wrong_sha.returncode, 0)
                self.assertIn('does not match requested --sha', p_wrong_sha.stderr)
                self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha1}')

                # 3. Negative: dirty git worktree -> REFUSED, current unchanged
                cli_copy = repo_dir / 'rebang' / 'fav_server' / 'cli.py'
                orig_cli = cli_copy.read_text(encoding='utf-8')
                cli_copy.write_text(orig_cli + '\n# unreviewed local change\n', encoding='utf-8')
                try:
                    p_dirty = subprocess.run(
                        [
                            'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                            '--sha', sha1,
                            '--source', str(repo_dir),
                            '--opt-dir', str(opt_dir),
                            '--tcp-health-url', health_url,
                            '--python', sys.executable,
                            '--skip-systemctl', '--allow-non-root',
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(p_dirty.returncode, 0)
                    self.assertIn('dirty', p_dirty.stderr)
                finally:
                    cli_copy.write_text(orig_cli, encoding='utf-8')

                # 4. Negative: tarball without --source-sha256 or with wrong sha256 -> REFUSED
                p_no_sum = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha2,
                        '--source', str(tarball),
                        '--opt-dir', str(opt_dir),
                        '--tcp-health-url', health_url,
                        '--python', sys.executable,
                        '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(p_no_sum.returncode, 0)
                self.assertIn('--source-sha256', p_no_sum.stderr)

                p_bad_sum = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha2,
                        '--source', str(tarball),
                        '--source-sha256', '0' * 64,
                        '--opt-dir', str(opt_dir),
                        '--tcp-health-url', health_url,
                        '--python', sys.executable,
                        '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(p_bad_sum.returncode, 0)
                self.assertIn('sha256 mismatch', p_bad_sum.stderr)
                self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha1}')

                # 5. Positive: tarball deploy with exact approved --source-sha256 -> SUCCEEDS
                p2 = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha2,
                        '--source', str(tarball),
                        '--source-sha256', tarball_sha256,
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

                # 6. Negative: tampered existing release directory rejected on both re-deploy AND rollback
                rel1_cli = opt_dir / 'releases' / sha1 / 'rebang' / 'fav_server' / 'cli.py'
                rel1_orig = rel1_cli.read_text(encoding='utf-8')
                rel1_cli.write_text(rel1_orig + '\n# tampered\n', encoding='utf-8')
                try:
                    p_tamper_rb = subprocess.run(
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
                    self.assertNotEqual(p_tamper_rb.returncode, 0)
                    self.assertIn('checksum mismatch', p_tamper_rb.stderr)
                    self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha2}')

                    p_tamper_redep = subprocess.run(
                        [
                            'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                            '--sha', sha1,
                            '--source', str(repo_dir),
                            '--opt-dir', str(opt_dir),
                            '--tcp-health-url', health_url,
                            '--python', sys.executable,
                            '--skip-systemctl', '--allow-non-root',
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(p_tamper_redep.returncode, 0)
                    self.assertIn('checksum mismatch', p_tamper_redep.stderr)
                    self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha2}')
                finally:
                    rel1_cli.write_text(rel1_orig, encoding='utf-8')

                # 7. Positive rollback to verified sha1 -> SUCCEEDS & DB untouched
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

                # 8. N4: failed health probe automatically reverts current back to sha1
                p_fail_probe = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha2,
                        '--source', str(tarball),
                        '--source-sha256', tarball_sha256,
                        '--opt-dir', str(opt_dir),
                        '--socket', str(tmp / 'nonexistent.sock'),
                        '--health-timeout', '1',
                        '--python', sys.executable,
                        '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(p_fail_probe.returncode, 0)
                self.assertEqual(os.readlink(opt_dir / 'current'), f'releases/{sha1}')
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=5.0)

            p_bad_sha = subprocess.run(
                ['bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy', '--sha', 'short', '--source', str(repo_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_bad_sha.returncode, 0)

            p_bad_dir = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                    '--sha', sha1, '--source', str(repo_dir), '--opt-dir', '/var/www/fav', '--dry-run',
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_bad_dir.returncode, 0)

    def test_pull_script_offline_guards_and_unreadable_key_records_alert(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-l3-pull-', dir=_internal_disk_temp_base()) as td:
            tmp = Path(td)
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

            # N2: Missing/unreadable SSH key MUST still run check and overwrite stale healthy=true state
            state_path = tmp / 'state' / 'ops.json'
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps({'healthy': True, 'checked_at': '2026-01-01T00:00:00Z'}), encoding='utf-8')
            p_nokey = subprocess.run(
                [
                    'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                    '--stage', str(tmp / 'stage'),
                    '--state-file', str(state_path),
                    '--key', str(tmp / 'missing-key'),
                    '--python', sys.executable,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_nokey.returncode, 0)
            updated = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertFalse(updated['healthy'])
            self.assertIn('rsync_failed', {a['code'] for a in updated['alerts']})

    def test_systemd_units_hardening_invariants(self) -> None:
        svc = (DEPLOY_DIR / 'shiguang-fav.service').read_text(encoding='utf-8')
        for required in (
            'User=sgfav',
            'Group=www-data',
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
            '/opt/shiguang-fav/current/tools/fav_server_entry.py',
        ):
            self.assertIn(required, svc, f'shiguang-fav.service missing {required}')
        self.assertNotIn('Group=sgfav', svc, 'B2 regression: shiguang-fav.service must use Group=www-data')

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

        log_fmt_block = fav_conf.split('log_format shiguang_fav_sanitized', 1)[1].split(';', 1)[0]
        for forbidden in ('$request_uri', '$args', '$query_string', '$http_cookie', '$request_body'):
            self.assertNotIn(forbidden, log_fmt_block, f'sanitized log_format must not contain {forbidden}')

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
            self.assertNotIn('AGE-SECRET-KEY-PQ-1', text, f'PQ secret key literal found in {path}')
            self.assertNotIn('BEGIN OPENSSH PRIVATE KEY', text, f'private key literal found in {path}')

    def test_launchd_plist_valid_and_internal_disk_only(self) -> None:
        plist_path = DEPLOY_DIR / 'fav-backup-pull.launchd.plist.example'
        raw = plist_path.read_bytes()
        data = plistlib.loads(raw)
        self.assertEqual(data['Label'], 'local.shiguang.fav-backup-pull')
        self.assertEqual(data['UserName'], 'kwin')
        intervals = data['StartCalendarInterval']
        self.assertEqual(sorted(item['Minute'] for item in intervals), [12, 42])
        rendered_values = json.dumps(data)
        self.assertNotIn('/Volumes/', rendered_values)
        self.assertNotIn('health.json', rendered_values)

    def test_python_310_compatibility_and_stdlib_only_audit(self) -> None:
        py_files = (
            TOOLS_DIR / 'fav_server_entry.py',
            TOOLS_DIR / 'fav_backup_do.py',
            TOOLS_DIR / 'fav_backup_check.py',
            TOOLS_DIR / 'verify_fav_restore.py',
        )
        stdlib = sys.stdlib_module_names
        for path in py_files:
            src = path.read_text(encoding='utf-8')
            tree = ast.parse(src, filename=str(path))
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
