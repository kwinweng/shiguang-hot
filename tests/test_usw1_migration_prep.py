"""Offline verification tests for shiguang-prod-usw1 slot migration code prep.

100% offline, zero network calls, zero real credentials, zero touches to DO/usw1/tg.db.
Covers:
- All 11 templates in deploy/usw1/ (tmpfiles.d, systemd units/timers, nginx configs, LaunchAgent plist)
- deploy/fav-do-setup.sh new-slot flags, B3 tmpfiles.d enforcement, permission collision guards, and rollback
- deploy/fav-do-deploy.sh new-slot forbidden paths and real usw1 ExecStart deploy/probe/rollback
- tools/fav_backup_pull.sh legacy direct argv regression, IAP ProxyCommand isolation, failure alerting, and SIGTERM cleanup
"""
from __future__ import annotations

import grp
import hashlib
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.test_fav_l3_ops_and_restore import (
    FAKE_AGE_PUB,
    FAKE_SSH_ED25519_PUB,
    _internal_disk_temp_base,
    _make_temp_git_release_repo,
    _parse_systemd_execstart,
    _write_mock_age_bin,
)

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = ROOT / 'deploy'
USW1_DIR = DEPLOY_DIR / 'usw1'
TOOLS_DIR = ROOT / 'tools'
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'fav_synthetic'

EXPECTED_USW1_FILES = (
    'tmpfiles-shiguang-hot.conf',
    'shiguang-fav.service',
    'shiguang-fav-backup.service',
    'shiguang-fav-backup.timer',
    'news-sync.service',
    'news-sync.timer',
    '30-hot-fav-zones.conf',
    '30-hot-headers.conf',
    '30-hot-fav-location.conf',
    '30-hot.conf.example',
    'fav-backup-pull.launchagent.plist.example',
)


def _write_exec(path: Path, body: str) -> Path:
    path.write_text(body, encoding='utf-8')
    os.chmod(path, 0o755)
    return path


class TestUsw1TemplatesAudit(unittest.TestCase):
    def test_all_11_templates_present_and_secret_free(self) -> None:
        actual = sorted(p.name for p in USW1_DIR.iterdir() if p.is_file())
        self.assertEqual(actual, sorted(EXPECTED_USW1_FILES))
        for name in EXPECTED_USW1_FILES:
            text = (USW1_DIR / name).read_text(encoding='utf-8')
            for forbidden in (
                'AGE-SECRET-KEY-1',
                'AGE-SECRET-KEY-PQ-1',
                'BEGIN OPENSSH PRIVATE KEY',
                'BEGIN RSA PRIVATE KEY',
                'BEGIN PRIVATE KEY',
                '/' 'Users/',
                '/' 'opt/homebrew/bin/' 'python3',
            ):
                self.assertNotIn(forbidden, text, f'forbidden literal {forbidden!r} in deploy/usw1/{name}')

    def test_tmpfiles_and_systemd_units_b3_isolation_invariants(self) -> None:
        tf = (USW1_DIR / 'tmpfiles-shiguang-hot.conf').read_text(encoding='utf-8')
        non_comment = [ln.strip() for ln in tf.splitlines() if ln.strip() and not ln.strip().startswith('#')]
        self.assertEqual(non_comment, ['d /run/shiguang-hot 0750 sg-hot www-data -'])

        fav_svc = (USW1_DIR / 'shiguang-fav.service').read_text(encoding='utf-8')
        for req in (
            'User=sg-hot',
            'Group=www-data',
            'SupplementaryGroups=sg-hot',
            'WorkingDirectory=/srv/shiguang/hot/current',
            'RuntimeDirectory=shiguang-hot',
            'RuntimeDirectoryMode=0750',
            'RuntimeDirectoryPreserve=yes',
            'UMask=0007',
            'MemoryMax=192M',
            'CPUQuota=60%',
            'RestrictAddressFamilies=AF_UNIX',
            'ProtectSystem=strict',
            'NoNewPrivileges=true',
            'ReadOnlyPaths=/var/www/news-public /srv/shiguang/hot/releases',
            'ReadWritePaths=/srv/shiguang/hot/db /srv/shiguang/hot/auth /run/shiguang-hot',
            'InaccessiblePaths=/var/lib/shiguang-backups /etc/shiguang-hot',
            '--unix-socket /run/shiguang-hot/api.sock',
            '--db-path /srv/shiguang/hot/db/favorites.sqlite3',
            '--auth-path /srv/shiguang/hot/auth/owner.json',
            '--site-root /var/www/news-public/live',
            '--site-prev-root /var/www/news-public/live.news-sync-previous',
        ):
            self.assertIn(req, fav_svc, f'usw1/shiguang-fav.service missing {req}')
        self.assertNotIn('Group=sg-hot', fav_svc)

        bk_svc = (USW1_DIR / 'shiguang-fav-backup.service').read_text(encoding='utf-8')
        for req in (
            'User=sg-hot',
            'Group=sg-hot',
            'WorkingDirectory=/srv/shiguang/hot/current',
            '--db-path /srv/shiguang/hot/db/favorites.sqlite3',
            '--backups-dir /var/lib/shiguang-backups/hot',
            '--recipient-file /etc/shiguang-hot/backup-recipient.pub',
            'RestrictAddressFamilies=AF_UNIX',
            'ProtectSystem=strict',
            'ReadOnlyPaths=/etc/shiguang-hot /srv/shiguang/hot/releases',
            'ReadWritePaths=/srv/shiguang/hot/db /var/lib/shiguang-backups/hot',
            'InaccessiblePaths=/srv/shiguang/hot/auth /var/www/news-public /run/shiguang-hot',
        ):
            self.assertIn(req, bk_svc, f'usw1/shiguang-fav-backup.service missing {req}')
        self.assertNotIn('-/run/shiguang-hot', bk_svc)

        bk_timer = (USW1_DIR / 'shiguang-fav-backup.timer').read_text(encoding='utf-8')
        self.assertIn('*:07/30:00', bk_timer)
        self.assertIn('Unit=shiguang-fav-backup.service', bk_timer)

        ns_svc = (USW1_DIR / 'news-sync.service').read_text(encoding='utf-8')
        for req in (
            'User=sg-hot-sync',
            'Group=www-data',
            'ExecStart=/usr/local/libexec/news-sync.sh --target /var/www/news-public/live',
            'ProtectSystem=strict',
            'ReadWritePaths=/var/www/news-public',
            'InaccessiblePaths=/srv/shiguang/hot /etc/shiguang-hot /var/lib/shiguang-backups /run/shiguang-hot',
        ):
            self.assertIn(req, ns_svc, f'usw1/news-sync.service missing {req}')
        self.assertNotIn('User=root', ns_svc)
        self.assertNotIn('-/run/shiguang-hot', ns_svc)

        ns_timer = (USW1_DIR / 'news-sync.timer').read_text(encoding='utf-8')
        self.assertIn('*:00/20:00', ns_timer)
        self.assertIn('Unit=news-sync.service', ns_timer)

    def test_nginx_templates_and_single_writer_gate(self) -> None:
        zones = (USW1_DIR / '30-hot-fav-zones.conf').read_text(encoding='utf-8')
        for req in (
            'zone=sgfav_login:2m rate=6r/m;',
            'zone=sgfav_write:2m rate=30r/m;',
            'zone=sgfav_read:2m rate=120r/m;',
            'log_format shiguang_fav_sanitized',
        ):
            self.assertIn(req, zones)
        log_fmt_block = zones.split('log_format shiguang_fav_sanitized', 1)[1].split(';', 1)[0]
        for forbidden in ('$request_uri', '$args', '$query_string', '$http_cookie', '$request_body'):
            self.assertNotIn(forbidden, log_fmt_block)

        headers = (USW1_DIR / '30-hot-headers.conf').read_text(encoding='utf-8')
        for req in (
            'X-Content-Type-Options "nosniff" always;',
            'Referrer-Policy "strict-origin-when-cross-origin" always;',
            'X-Frame-Options "SAMEORIGIN" always;',
            'X-Robots-Tag "noindex, nofollow" always;',
            'frame-src https://www.youtube-nocookie.com;',
            'Content-Security-Policy-Report-Only',
        ):
            self.assertIn(req, headers)

        loc = (USW1_DIR / '30-hot-fav-location.conf').read_text(encoding='utf-8')
        self.assertIn('include /etc/nginx/snippets/30-hot-headers.conf;', loc)
        self.assertIn('http://unix:/run/shiguang-hot/api.sock:', loc)
        self.assertNotIn('/run/shiguang-fav/api.sock', loc)
        self.assertEqual(loc.count('proxy_pass http://unix:/run/shiguang-hot/api.sock:;'), 6)

        site = (USW1_DIR / '30-hot.conf.example').read_text(encoding='utf-8')
        self.assertIn('root /var/www/news-public/live/rebang;', site)
        self.assertIn('location ^~ /api/ {', site)
        self.assertEqual(site.count('include /etc/nginx/snippets/30-hot-headers.conf;'), 3)
        # Single-writer gate: fav-location include MUST be commented out by default until Cutover Step 5
        active_lines = [ln.strip() for ln in site.splitlines() if ln.strip() and not ln.strip().startswith('#')]
        self.assertFalse(
            any('30-hot-fav-location.conf' in ln for ln in active_lines),
            '30-hot-fav-location.conf must stay commented out by default for Cutover Step 3b 404 verification',
        )
        self.assertIn('# include /etc/nginx/snippets/30-hot-fav-location.conf;', site)

    def test_usw1_launchagent_plist_placeholders_and_isolation(self) -> None:
        raw = (USW1_DIR / 'fav-backup-pull.launchagent.plist.example').read_bytes()
        data = plistlib.loads(raw)
        self.assertEqual(data['Label'], 'local.shiguang.fav-backup-pull-usw1')
        self.assertNotIn('UserName', data)
        self.assertEqual(sorted(item['Minute'] for item in data['StartCalendarInterval']), [12, 42])
        args = data['ProgramArguments']
        self.assertIn('--iap-instance', args)
        self.assertIn('shiguang-prod-usw1', args)
        self.assertIn('--host-key-alias', args)
        self.assertIn('--iap-credentials-file', args)
        self.assertIn('--iap-python', args)
        self.assertIn('__CLOUDSDK_PYTHON__', args)
        self.assertIn('--stage', args)
        stage_val = args[args.index('--stage') + 1]
        state_val = args[args.index('--state-file') + 1]
        self.assertNotEqual(stage_val, '__HOME__/projects/shiguang-news-publish/fav-backup-stage')
        self.assertNotEqual(state_val, '__HOME__/projects/shiguang-news-publish/state/fav-backup-ops-status.json')
        rendered = json.dumps(data)
        self.assertNotIn('/Volumes/', rendered)
        self.assertNotIn('health.json', rendered)


class TestUsw1SetupAndDeployScripts(unittest.TestCase):
    def test_setup_usw1_check_only_positive_and_negative_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-usw1-setup-') as td:
            tmp = Path(td)
            ssh_pub = tmp / 'reader.pub'
            ssh_pub.write_text(FAKE_SSH_ED25519_PUB + '\n', encoding='utf-8')
            age_pub = tmp / 'age.pub'
            age_pub.write_text(FAKE_AGE_PUB + '\n', encoding='utf-8')
            slot_root = tmp / 'srv-hot'
            bak_dir = tmp / 'shiguang-backups' / 'hot'
            etc_dir = tmp / 'etc-hot'
            ro_home = tmp / 'ro-home'
            pub_parent = tmp / 'news-public'

            base_cmd = [
                'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                '--check-only',
                '--reader-key', str(ssh_pub),
                '--age-recipient-file', str(age_pub),
                '--opt-dir', str(slot_root),
                '--srv-dir', str(slot_root),
                '--etc-dir', str(etc_dir),
                '--ro-home', str(ro_home),
                '--backups-dir', str(bak_dir),
                '--app-user', 'sg-hot',
                '--sync-user', 'sg-hot-sync',
                '--public-parent', str(pub_parent),
                '--systemd-src-dir', str(USW1_DIR),
                '--tmpfiles-conf', str(USW1_DIR / 'tmpfiles-shiguang-hot.conf'),
                '--install-news-sync',
                '--python', sys.executable,
            ]
            p_ok = subprocess.run(base_cmd, capture_output=True, text=True, check=False)
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            self.assertIn('DRY-RUN/CHECK-ONLY complete', p_ok.stdout)
            self.assertIn('sgfav-ro excluded', p_ok.stdout)
            self.assertIn(f'rrsync -ro {bak_dir}', p_ok.stdout)
            self.assertIn('tmpfiles.d config validated', p_ok.stdout)
            self.assertIn('systemd-tmpfiles --create before units', p_ok.stdout)

            # Negative 1: unified opt==srv without external --backups-dir -> REFUSED
            p_same_no_ext = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--opt-dir', str(slot_root),
                    '--srv-dir', str(slot_root),
                    '--etc-dir', str(etc_dir),
                    '--ro-home', str(ro_home),
                    '--skip-systemd',
                    '--python', sys.executable,
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_same_no_ext.returncode, 0)
            self.assertIn('external --backups-dir', p_same_no_ext.stderr)

            # Negative 2: --backups-dir shell metachars/spaces/newlines -> REFUSED
            for bad_bak in (
                '/tmp/bad space/hot',
                '/tmp/bad;rm/hot',
                '/tmp/bad"quote/hot',
                '/tmp/x/hot\n" ssh-ed25519 ATTACKERKEY evil',
                '/tmp/x/hot\n',
                str(slot_root / 'db'),
                str(slot_root / 'auth'),
                str(slot_root / 'releases'),
                '/var/www/backups',
            ):
                p_bad = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                        '--check-only',
                        '--opt-dir', str(slot_root),
                        '--srv-dir', str(slot_root),
                        '--backups-dir', bad_bak,
                        '--skip-systemd',
                        '--python', sys.executable,
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(p_bad.returncode, 0, f'expected refusal for --backups-dir={bad_bak!r}')

            # Negative 2b: newline injection in --app-user and --sync-user -> REFUSED
            for bad_flag, bad_val in (
                ('--app-user', 'sg-hot\nevil'),
                ('--sync-user', 'sg-hot-sync\nevil'),
            ):
                p_nl_u = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                        '--check-only',
                        '--opt-dir', str(tmp / 'opt2'),
                        '--srv-dir', str(tmp / 'srv2'),
                        bad_flag, bad_val,
                        '--skip-systemd',
                        '--python', sys.executable,
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(p_nl_u.returncode, 0, f'expected refusal for {bad_flag}={bad_val!r}')

            # Negative 2c: --backups-dir under srv-dir/releases even when opt-dir != srv-dir -> REFUSED
            p_srv_rel = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--opt-dir', str(tmp / 'opt-sep'),
                    '--srv-dir', str(tmp / 'srv-sep'),
                    '--backups-dir', str(tmp / 'srv-sep' / 'releases'),
                    '--skip-systemd',
                    '--python', sys.executable,
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_srv_rel.returncode, 0)

            # Negative 2d: B1 guard — external backups root:sg-hot 0750 + Group=www-data without SupplementaryGroups=sg-hot -> REFUSED
            bad_units_dir = tmp / 'bad-units-no-supp'
            shutil.copytree(USW1_DIR, bad_units_dir)
            fav_u = bad_units_dir / 'shiguang-fav.service'
            fav_u.write_text(
                '\n'.join(ln for ln in fav_u.read_text(encoding='utf-8').splitlines() if not ln.startswith('SupplementaryGroups=')) + '\n',
                encoding='utf-8',
            )
            no_supp_cmd = [str(bad_units_dir) if tok == str(USW1_DIR) else tok for tok in base_cmd]
            p_no_supp = subprocess.run(no_supp_cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(p_no_supp.returncode, 0)
            self.assertIn('SupplementaryGroups=sg-hot', p_no_supp.stderr)

            # Negative 2e: --install-news-sync without --sync-user on non-root news-sync.service -> REFUSED
            no_sync_cmd: list[str] = []
            skip_next = False
            for tok in base_cmd:
                if skip_next:
                    skip_next = False
                    continue
                if tok in ('--sync-user', '--public-parent'):
                    skip_next = True
                    continue
                no_sync_cmd.append(tok)
            p_no_sync = subprocess.run(no_sync_cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(p_no_sync.returncode, 0)
            self.assertIn('--sync-user', p_no_sync.stderr)

            # Negative 3: --systemd-src-dir deploy/usw1 WITHOUT --tmpfiles-conf -> REFUSED
            no_tf_cmd = [tok for tok in base_cmd if tok not in ('--tmpfiles-conf', str(USW1_DIR / 'tmpfiles-shiguang-hot.conf'))]
            p_no_tf = subprocess.run(no_tf_cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(p_no_tf.returncode, 0)
            self.assertIn('--tmpfiles-conf', p_no_tf.stderr)

            # Negative 4: --app-user mismatch against unit User= -> REFUSED
            bad_user_cmd = [
                'sgfav' if tok == 'sg-hot' else tok
                for tok in base_cmd
            ]
            p_bad_user = subprocess.run(bad_user_cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(p_bad_user.returncode, 0)

            # Negative 5: --public-parent without --sync-user -> REFUSED
            p_pub_no_sync = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--opt-dir', str(tmp / 'opt'),
                    '--srv-dir', str(tmp / 'srv'),
                    '--public-parent', str(pub_parent),
                    '--skip-systemd',
                    '--python', sys.executable,
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_pub_no_sync.returncode, 0)
            self.assertIn('--sync-user', p_pub_no_sync.stderr)

            # Negative 6: removed --runtime-dir-name flag -> REFUSED
            p_removed = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    '--check-only',
                    '--runtime-dir-name', 'shiguang-hot',
                    '--python', sys.executable,
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_removed.returncode, 0)
            self.assertIn('unknown option', p_removed.stderr)

            # Positive rollback --dry-run preserves tmpfiles.d and supports new flags
            p_rb = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-setup.sh'),
                    'rollback', '--dry-run',
                    '--ro-home', str(ro_home),
                    '--srv-dir', str(slot_root),
                    '--backups-dir', str(bak_dir),
                    '--app-user', 'sg-hot',
                    '--python', sys.executable,
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_rb.returncode, 0, p_rb.stdout + p_rb.stderr)
            self.assertIn('PRESERVE /etc/tmpfiles.d/', p_rb.stdout)
            self.assertIn(str(bak_dir), p_rb.stdout)

    def test_deploy_usw1_forbidden_paths_and_real_execstart_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory(prefix='sgfav-usw1-dep-') as td:
            tmp = Path(td)
            repo_dir, sha1, sha2, tarball, tarball_sha256 = _make_temp_git_release_repo(tmp)

            # 1. New slot forbidden paths rejected across deploy/status
            for bad_opt in (
                '/srv/shiguang/hot/db',
                '/srv/shiguang/hot/db/sub',
                '/srv/shiguang/hot/auth',
                '/var/lib/shiguang-backups',
                '/var/lib/shiguang-backups/hot',
                '/etc/shiguang-hot',
            ):
                p_bad = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha1, '--source', str(repo_dir),
                        '--opt-dir', bad_opt, '--python', sys.executable, '--dry-run',
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(p_bad.returncode, 0, f'deploy should reject {bad_opt}')
                self.assertIn('forbidden', p_bad.stderr)

            # 2. Deploy sha1 & sha2 into unified slot root, run REAL usw1 ExecStart, probe & rollback
            slot_root = tmp / 'srv-hot'
            db_dir = slot_root / 'db'
            auth_dir = slot_root / 'auth'
            bak_dir = tmp / 'backups' / 'hot'
            unrelated_cwd = tmp / 'unrelated-cwd'
            for d in (db_dir, auth_dir, bak_dir, unrelated_cwd):
                d.mkdir(parents=True, exist_ok=True)
            os.chmod(db_dir, 0o700)
            os.chmod(auth_dir, 0o700)

            p_dep1 = subprocess.run(
                [
                    'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                    '--sha', sha1, '--source', str(repo_dir),
                    '--opt-dir', str(slot_root), '--python', sys.executable,
                    '--skip-systemctl', '--skip-healthcheck', '--allow-non-root',
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_dep1.returncode, 0, p_dep1.stdout + p_dep1.stderr)
            entry_script = slot_root / 'current' / 'tools' / 'fav_server_entry.py'
            db_path = db_dir / 'favorites.sqlite3'
            auth_path = auth_dir / 'owner.json'

            subprocess.run(
                [
                    sys.executable, '-I', '-B', str(entry_script), 'init-db',
                    '--db-path', str(db_path), '--auth-path', str(auth_path),
                    '--site-root', str(FIXTURE_DIR / 'site_live'),
                ],
                cwd=unrelated_cwd, check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [
                    sys.executable, '-I', '-B', str(entry_script), 'passwd',
                    '--auth-path', str(auth_path), '--db-path', str(db_path),
                    '--password-stdin', '--iterations', '10000',
                ],
                cwd=unrelated_cwd, input='usw1-test-pass-2027\n', check=True, capture_output=True, text=True,
            )
            db_sha_before = hashlib.sha256(db_path.read_bytes()).hexdigest()

            sock_dir = Path(tempfile.mkdtemp(prefix='sgusw1-', dir='/tmp'))
            os.chmod(sock_dir, 0o750)
            os.chown(sock_dir, -1, os.getegid())
            sock_path = sock_dir / 'api.sock'
            raw_cmd = _parse_systemd_execstart(USW1_DIR / 'shiguang-fav.service')
            self.assertIn('-I', raw_cmd)
            self.assertIn('-B', raw_cmd)
            repl = {
                '/usr/bin/python3': sys.executable,
                '/srv/shiguang/hot/current/tools/fav_server_entry.py': str(entry_script),
                '/run/shiguang-hot/api.sock': str(sock_path),
                '/srv/shiguang/hot/db/favorites.sqlite3': str(db_path),
                '/srv/shiguang/hot/auth/owner.json': str(auth_path),
                '/var/www/news-public/live': str(FIXTURE_DIR / 'site_live'),
                '/var/www/news-public/live.news-sync-previous': str(FIXTURE_DIR / 'site_prev'),
            }
            cmd = [repl.get(tok, tok) for tok in raw_cmd]
            srv_proc = subprocess.Popen(cmd, cwd=unrelated_cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                cur_group = grp.getgrgid(os.getegid()).gr_name
                p_dep2 = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'deploy',
                        '--sha', sha2, '--source', str(tarball), '--source-sha256', tarball_sha256,
                        '--opt-dir', str(slot_root), '--socket', str(sock_path),
                        '--expected-socket-group', cur_group,
                        '--python', sys.executable, '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(p_dep2.returncode, 0, p_dep2.stdout + p_dep2.stderr)
                self.assertEqual(os.readlink(slot_root / 'current'), f'releases/{sha2}')

                p_rb = subprocess.run(
                    [
                        'bash', str(DEPLOY_DIR / 'fav-do-deploy.sh'), 'rollback', sha1,
                        '--opt-dir', str(slot_root), '--socket', str(sock_path),
                        '--expected-socket-group', cur_group,
                        '--python', sys.executable, '--skip-systemctl', '--allow-non-root',
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(p_rb.returncode, 0, p_rb.stdout + p_rb.stderr)
                self.assertEqual(os.readlink(slot_root / 'current'), f'releases/{sha1}')
                self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), db_sha_before)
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
                shutil.rmtree(sock_dir, ignore_errors=True)

            # 3. Also run REAL usw1 shiguang-fav-backup.service ExecStart from unrelated cwd
            mock_age = _write_mock_age_bin(tmp)
            recip = tmp / 'backup-recipient.pub'
            recip.write_text(FAKE_AGE_PUB + '\n', encoding='utf-8')
            raw_bk = _parse_systemd_execstart(USW1_DIR / 'shiguang-fav-backup.service')
            bk_repl = {
                '/usr/bin/python3': sys.executable,
                '/srv/shiguang/hot/current/tools/fav_backup_do.py': str(slot_root / 'current' / 'tools' / 'fav_backup_do.py'),
                '/srv/shiguang/hot/db/favorites.sqlite3': str(db_path),
                '/var/lib/shiguang-backups/hot': str(bak_dir),
                '/etc/shiguang-hot/backup-recipient.pub': str(recip),
            }
            bk_cmd = [bk_repl.get(tok, tok) for tok in raw_bk] + ['--static-reserve-bytes', '0', '--age-bin', str(mock_age)]
            p_bk = subprocess.run(bk_cmd, cwd=unrelated_cwd, capture_output=True, text=True, check=False)
            self.assertEqual(p_bk.returncode, 0, p_bk.stdout + p_bk.stderr)


class TestFavBackupPullIapAndLegacyRegression(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_obj = tempfile.TemporaryDirectory(prefix='sgfav-usw1-pull-', dir=_internal_disk_temp_base())
        self.tmp = Path(self._tmp_obj.name)
        self.fake_home = self.tmp / 'home'
        (self.fake_home / '.ssh').mkdir(parents=True, mode=0o700)
        self.ssh_key = self.fake_home / '.ssh' / 'id_ed25519_ro'
        self.ssh_key.write_text('dummy-synthetic-key-not-real\n', encoding='utf-8')
        os.chmod(self.ssh_key, 0o600)
        self.known_hosts = self.fake_home / '.ssh' / 'known_hosts'
        self.known_hosts.write_text('shiguang-prod-usw1 ssh-ed25519 AAAA\n', encoding='utf-8')
        self.creds = self.tmp / 'sa-creds.json'
        self.creds.write_text('{"type":"service_account","project_id":"shiguang-notes-test"}\n', encoding='utf-8')
        os.chmod(self.creds, 0o600)

    def tearDown(self) -> None:
        self._tmp_obj.cleanup()

    def _seed_healthy_stage(self, stage: Path) -> None:
        stage.mkdir(parents=True, exist_ok=True)
        now_dt = datetime.now(timezone.utc) - timedelta(minutes=5)
        stamp = now_dt.strftime('%Y%m%dT%H%M%SZ')
        fname = f'fav-{stamp}-rev7.sqlite3.age'
        payload = b'synthetic-encrypted-vault-bytes'
        (stage / fname).write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        (stage / f'{fname}.sha256').write_text(f'{digest}  {fname}\n', encoding='utf-8')
        status = {
            'schema': 'rebang.fav-backup-status/1',
            'checked_at': now_dt.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'ok': True,
            'error': None,
            'server_rev': 7,
            'latest_rev': 7,
            'last_local_backup_at': now_dt.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'disk_free_bytes': 10 * 1024 * 1024 * 1024,
            'db_bytes': 1024 * 1024,
        }
        (stage / 'status.json').write_text(json.dumps(status), encoding='utf-8')

    def test_legacy_direct_mode_exact_rsync_and_ssh_argv_unchanged(self) -> None:
        stage = self.tmp / 'stage-legacy'
        state_file = self.tmp / 'state' / 'legacy-ops.json'
        self._seed_healthy_stage(stage)
        record_file = self.tmp / 'rsync-argv.json'
        mock_rsync = _write_exec(
            self.tmp / 'mock-rsync',
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
Path({str(record_file)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')
raise SystemExit(0)
""",
        )
        env = {
            'PATH': '/usr/bin:/bin',
            'HOME': str(self.fake_home),
            'FAV_BACKUP_RSYNC_BIN': str(mock_rsync),
        }
        proc = subprocess.run(
            [
                'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                '--stage', str(stage),
                '--state-file', str(state_file),
                '--key', str(self.ssh_key),
                '--remote', 'sgfav-ro@159.65.11.18',
                '--python', sys.executable,
            ],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        argv = json.loads(record_file.read_text(encoding='utf-8'))
        expected_ssh = (
            f'/usr/bin/ssh -F none -i {self.ssh_key} -o IdentitiesOnly=yes '
            f'-o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes '
            f'-o UserKnownHostsFile={self.fake_home}/.ssh/known_hosts '
            f'-o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4'
        )
        self.assertEqual(
            argv,
            [
                '-rt', '--timeout=120', '--max-size=600m',
                '--exclude=.*',
                '--include=status.json',
                '--include=fav-*.sqlite3.age',
                '--include=fav-*.sqlite3.age.sha256',
                '--exclude=*',
                '-e', expected_ssh,
                'sgfav-ro@159.65.11.18:./',
                f'{stage}/',
            ],
        )

    def test_iap_mode_proxycommand_env_isolation_and_cleanup(self) -> None:
        stage = self.tmp / 'stage-usw1'
        state_file = self.tmp / 'state' / 'usw1-ops.json'
        self._seed_healthy_stage(stage)
        gcloud_log = self.tmp / 'gcloud-invoked.json'
        rsync_log = self.tmp / 'rsync-invoked.json'

        mock_gcloud = _write_exec(
            self.tmp / 'mock-gcloud',
            f"""#!{sys.executable}
import json, os, stat, sys
from pathlib import Path
cfg_dir = os.environ.get('CLOUDSDK_CONFIG', '')
cfg_mode = stat.S_IMODE(os.lstat(cfg_dir).st_mode) if cfg_dir and os.path.isdir(cfg_dir) else None
cfg_files = sorted(os.listdir(cfg_dir)) if cfg_dir and os.path.isdir(cfg_dir) else []
Path({str(gcloud_log)!r}).write_text(json.dumps({{
    'argv': sys.argv[1:],
    'env': dict(os.environ),
    'cfg_mode': cfg_mode,
    'cfg_files': cfg_files,
}}), encoding='utf-8')
raise SystemExit(0)
""",
        )

        # Mock rsync parses `-e`, extracts ProxyCommand wrapper, and executes it to verify real env isolation.
        mock_rsync = _write_exec(
            self.tmp / 'mock-rsync-iap',
            f"""#!{sys.executable}
import json, shlex, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
e_val = args[args.index('-e') + 1]
ssh_tokens = shlex.split(e_val)
proxy_tok = [t for t in ssh_tokens if t.startswith('ProxyCommand=')][0]
wrapper = proxy_tok.split('=', 1)[1]
Path({str(rsync_log)!r}).write_text(json.dumps({{'argv': args, 'ssh_tokens': ssh_tokens, 'wrapper': wrapper}}), encoding='utf-8')
res = subprocess.run([wrapper], check=False)
raise SystemExit(res.returncode)
""",
        )

        env = {
            'PATH': '/usr/bin:/bin',
            'HOME': str(self.fake_home),
            'FAV_BACKUP_RSYNC_BIN': str(mock_rsync),
            # Polluted ambient CLOUDSDK_* that MUST be stripped by `env -i`
            'CLOUDSDK_CONFIG': '/tmp/polluted-global-gcloud',
            'CLOUDSDK_ACTIVE_CONFIG_NAME': 'leaked-personal',
            'CLOUDSDK_PROXY_ADDRESS': '9.9.9.9',
            'HTTP_PROXY': 'http://9.9.9.9:8080',
        }
        proc = subprocess.run(
            [
                'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                '--stage', str(stage),
                '--state-file', str(state_file),
                '--remote', 'sgfav-ro@127.0.0.1',
                '--key', str(self.ssh_key),
                '--known-hosts', str(self.known_hosts),
                '--iap-instance', 'shiguang-prod-usw1',
                '--iap-zone', 'us-west1-b',
                '--iap-project', 'shiguang-notes-test',
                '--host-key-alias', 'shiguang-prod-usw1',
                '--iap-credentials-file', str(self.creds),
                '--iap-gcloud', str(mock_gcloud),
                '--iap-python', sys.executable,
                '--iap-proxy-type', 'http',
                '--iap-proxy-address', '127.0.0.1',
                '--iap-proxy-port', '7897',
                '--python', sys.executable,
            ],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        r_data = json.loads(rsync_log.read_text(encoding='utf-8'))
        ssh_tokens = r_data['ssh_tokens']
        self.assertIn('-F', ssh_tokens)
        self.assertIn('StrictHostKeyChecking=yes', ssh_tokens)
        self.assertIn('HostKeyAlias=shiguang-prod-usw1', ssh_tokens)
        self.assertIn(f'UserKnownHostsFile={self.known_hosts}', ssh_tokens)

        g_data = json.loads(gcloud_log.read_text(encoding='utf-8'))
        self.assertEqual(
            g_data['argv'],
            [
                'compute', 'start-iap-tunnel', 'shiguang-prod-usw1', '22',
                '--project=shiguang-notes-test', '--zone=us-west1-b',
                '--listen-on-stdin', '--verbosity=error',
            ],
        )
        g_env = g_data['env']
        self.assertNotIn('CLOUDSDK_ACTIVE_CONFIG_NAME', g_env)
        self.assertNotIn('HTTP_PROXY', g_env)
        self.assertEqual(g_env['CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE'], str(self.creds))
        self.assertEqual(g_env['CLOUDSDK_PYTHON'], sys.executable)
        self.assertEqual(g_env['CLOUDSDK_CORE_DISABLE_PROMPTS'], '1')
        self.assertEqual(g_env['CLOUDSDK_PROXY_TYPE'], 'http')
        self.assertEqual(g_env['CLOUDSDK_PROXY_ADDRESS'], '127.0.0.1')
        self.assertEqual(g_env['CLOUDSDK_PROXY_PORT'], '7897')
        self.assertNotEqual(g_env['CLOUDSDK_CONFIG'], '/tmp/polluted-global-gcloud')
        self.assertNotIn('/Volumes/', g_env['CLOUDSDK_CONFIG'])
        self.assertEqual(g_data['cfg_mode'], 0o700)
        self.assertEqual(g_data['cfg_files'], [])

        # Ephemeral TMP_IAP_DIR must be completely cleaned up after exit
        tmp_iap_dir = Path(r_data['wrapper']).parent
        self.assertFalse(tmp_iap_dir.exists(), f'ephemeral IAP tmp dir leaked: {tmp_iap_dir}')

        st_doc = json.loads(state_file.read_text(encoding='utf-8'))
        self.assertTrue(st_doc['healthy'])

    def test_iap_mode_refuses_default_stage_state_and_records_runtime_failures(self) -> None:
        base_env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.fake_home)}

        # 1. Missing --stage/--state-file -> REFUSED before touching default DO stage/state
        p_missing = subprocess.run(
            [
                'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                '--iap-instance', 'shiguang-prod-usw1',
                '--iap-zone', 'us-west1-b',
                '--iap-project', 'shiguang-notes-test',
                '--host-key-alias', 'shiguang-prod-usw1',
                '--iap-credentials-file', str(self.creds),
                '--python', sys.executable,
            ],
            env=base_env, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(p_missing.returncode, 0)
        self.assertIn('explicit non-default --stage and --state-file', p_missing.stderr)

        # 2. Explicitly passing default DO stage path -> REFUSED
        default_stage = self.fake_home / 'projects' / 'shiguang-news-publish' / 'fav-backup-stage'
        p_def = subprocess.run(
            [
                'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                '--stage', str(default_stage),
                '--state-file', str(self.tmp / 'state-usw1.json'),
                '--iap-instance', 'shiguang-prod-usw1',
                '--iap-zone', 'us-west1-b',
                '--iap-project', 'shiguang-notes-test',
                '--host-key-alias', 'shiguang-prod-usw1',
                '--iap-credentials-file', str(self.creds),
                '--python', sys.executable,
            ],
            env=base_env, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(p_def.returncode, 0)
        self.assertIn('refuses default DO stage/state', p_def.stderr)

        # 2b. Newline injection in IAP token -> REFUSED
        p_nl_iap = subprocess.run(
            [
                'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                '--stage', str(self.tmp / 'stage-nl'),
                '--state-file', str(self.tmp / 'state-nl.json'),
                '--iap-instance', 'shiguang-prod-usw1\nevil',
                '--iap-zone', 'us-west1-b',
                '--iap-project', 'shiguang-notes-test',
                '--host-key-alias', 'shiguang-prod-usw1',
                '--iap-credentials-file', str(self.creds),
                '--python', sys.executable,
            ],
            env=base_env, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(p_nl_iap.returncode, 0)
        self.assertIn('newlines', p_nl_iap.stderr)

        # 3. Runtime failures MUST NOT die before fav_backup_check.py; stale healthy=true MUST turn false
        loose_creds = self.tmp / 'loose-creds.json'
        loose_creds.write_text('{}\n', encoding='utf-8')
        os.chmod(loose_creds, 0o644)
        sym_creds = self.tmp / 'sym-creds.json'
        os.symlink(self.creds, sym_creds)
        old_py = _write_exec(
            self.tmp / 'fake-py39',
            '#!/bin/sh\nexit 1\n',
        )
        ok_gcloud = _write_exec(self.tmp / 'ok-gcloud', '#!/bin/sh\nexit 0\n')
        fail_rsync = _write_exec(self.tmp / 'fail-rsync', '#!/bin/sh\nexit 255\n')

        cases = [
            ('loose-mode-0644', ['--iap-credentials-file', str(loose_creds), '--iap-gcloud', str(ok_gcloud), '--iap-python', sys.executable], base_env),
            ('symlink-creds', ['--iap-credentials-file', str(sym_creds), '--iap-gcloud', str(ok_gcloud), '--iap-python', sys.executable], base_env),
            ('missing-creds', ['--iap-credentials-file', str(self.tmp / 'no-such.json'), '--iap-gcloud', str(ok_gcloud), '--iap-python', sys.executable], base_env),
            ('missing-gcloud', ['--iap-credentials-file', str(self.creds), '--iap-gcloud', str(self.tmp / 'no-gcloud'), '--iap-python', sys.executable], base_env),
            ('old-python-39', ['--iap-credentials-file', str(self.creds), '--iap-gcloud', str(ok_gcloud), '--iap-python', str(old_py)], base_env),
            ('tunnel-exit-255', ['--iap-credentials-file', str(self.creds), '--iap-gcloud', str(ok_gcloud), '--iap-python', sys.executable], {**base_env, 'FAV_BACKUP_RSYNC_BIN': str(fail_rsync)}),
        ]
        for label, extra_args, run_env in cases:
            with self.subTest(case=label):
                st_dir = self.tmp / f'stage-{label}'
                sf = self.tmp / f'state-{label}.json'
                sf.write_text(json.dumps({'healthy': True, 'checked_at': '2027-01-01T00:00:00Z'}), encoding='utf-8')
                res = subprocess.run(
                    [
                        'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                        '--stage', str(st_dir),
                        '--state-file', str(sf),
                        '--remote', 'sgfav-ro@127.0.0.1',
                        '--key', str(self.ssh_key),
                        '--known-hosts', str(self.known_hosts),
                        '--iap-instance', 'shiguang-prod-usw1',
                        '--iap-zone', 'us-west1-b',
                        '--iap-project', 'shiguang-notes-test',
                        '--host-key-alias', 'shiguang-prod-usw1',
                        '--python', sys.executable,
                        *extra_args,
                    ],
                    env=run_env, capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(res.returncode, 0, f'case {label} unexpectedly succeeded')
                updated = json.loads(sf.read_text(encoding='utf-8'))
                self.assertFalse(updated['healthy'], f'case {label} left state healthy=true')
                self.assertIn('rsync_failed', {a['code'] for a in updated['alerts']})

    def test_iap_mode_sigterm_stops_rsync_and_cleans_temp_dir(self) -> None:
        stage = self.tmp / 'stage-sigterm'
        state_file = self.tmp / 'state-sigterm.json'
        ready_marker = self.tmp / 'sigterm-ready.json'
        ok_gcloud = _write_exec(self.tmp / 'ok-gcloud-term', '#!/bin/sh\nexit 0\n')
        slow_rsync = _write_exec(
            self.tmp / 'slow-rsync',
            f"""#!{sys.executable}
import json, shlex, sys, time
from pathlib import Path
args = sys.argv[1:]
e_val = args[args.index('-e') + 1]
proxy_tok = [t for t in shlex.split(e_val) if t.startswith('ProxyCommand=')][0]
wrapper = proxy_tok.split('=', 1)[1]
Path({str(ready_marker)!r}).write_text(json.dumps({{'wrapper': wrapper}}), encoding='utf-8')
time.sleep(30)
""",
        )
        proc = subprocess.Popen(
            [
                'bash', str(TOOLS_DIR / 'fav_backup_pull.sh'),
                '--stage', str(stage),
                '--state-file', str(state_file),
                '--remote', 'sgfav-ro@127.0.0.1',
                '--key', str(self.ssh_key),
                '--known-hosts', str(self.known_hosts),
                '--iap-instance', 'shiguang-prod-usw1',
                '--iap-zone', 'us-west1-b',
                '--iap-project', 'shiguang-notes-test',
                '--host-key-alias', 'shiguang-prod-usw1',
                '--iap-credentials-file', str(self.creds),
                '--iap-gcloud', str(ok_gcloud),
                '--iap-python', sys.executable,
                '--python', sys.executable,
            ],
            env={
                'PATH': '/usr/bin:/bin',
                'HOME': str(self.fake_home),
                'FAV_BACKUP_RSYNC_BIN': str(slow_rsync),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 10.0
            while not ready_marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready_marker.exists(), 'slow_rsync never started')
            tmp_iap_dir = Path(json.loads(ready_marker.read_text(encoding='utf-8'))['wrapper']).parent
            self.assertTrue(tmp_iap_dir.is_dir())
            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=10.0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

        self.assertEqual(rc, 143)
        self.assertFalse(tmp_iap_dir.exists(), f'SIGTERM leaked ephemeral IAP dir: {tmp_iap_dir}')


if __name__ == '__main__':
    unittest.main()
