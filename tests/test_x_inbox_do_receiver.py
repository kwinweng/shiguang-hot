"""Offline tests for the DO X-inbox drop box (receiver, setup script, mini pull)."""
import hashlib
import os
import plistlib
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RECEIVER = ROOT / 'deploy' / 'x-inbox-receive.py'
SETUP = ROOT / 'deploy' / 'x-inbox-do-setup.sh'
PULL = ROOT / 'tools' / 'x_inbox_pull.sh'
PLIST = ROOT / 'deploy' / 'x-inbox-pull.launchd.plist'
NAME = 'x-posts-20261210T0700Z.json'
BODY = b'{"schema_version": 1, "synthetic": true}\n'
SHA = hashlib.sha256(BODY).hexdigest()


def receive(inbox, command, body=b'', extra_env=None):
    env = {'PATH': '/usr/bin:/bin'}
    if command is not None:
        env['SSH_ORIGINAL_COMMAND'] = command
    env.update(extra_env or {})
    return subprocess.run([sys.executable, '-I', '-S', str(RECEIVER), str(inbox)],
                          input=body, capture_output=True, env=env, timeout=30)


def listing(inbox):
    return sorted(os.listdir(inbox))


@pytest.fixture
def inbox(tmp_path):
    path = tmp_path / 'x-inbox'
    path.mkdir()
    return path


def test_ok_stores_read_only_file_atomically(inbox):
    res = receive(inbox, f'{NAME} {SHA}', BODY)
    assert res.returncode == 0, res.stderr
    assert res.stdout == f'OK {SHA}\n'.encode()
    assert listing(inbox) == [NAME]
    assert (inbox / NAME).read_bytes() == BODY
    assert stat.S_IMODE((inbox / NAME).stat().st_mode) == 0o444


def test_existing_is_never_overwritten(inbox):
    assert receive(inbox, f'{NAME} {SHA}', BODY).returncode == 0
    other = b'{"different": true}\n'
    res = receive(inbox, f'{NAME} {hashlib.sha256(other).hexdigest()}', other)
    assert res.returncode == 3
    assert res.stdout == b'EXISTS\n'
    assert (inbox / NAME).read_bytes() == BODY
    assert listing(inbox) == [NAME]


@pytest.mark.parametrize('name', [
    'x-posts-20261210T0730Z.json', 'x-posts-2026121T0700Z.json', 'X-posts-20261210T0700Z.json',
    'x-posts-20261210T0700Z.json.tmp', '.x-posts-20261210T0700Z.json', '../x-posts-20261210T0700Z.json',
    'x-posts-20261210T0700Z.json\n', 'x-posts-２０２61210T0700Z.json', 'x-posts-*.json', '',
])
def test_bad_name_rejected(inbox, name):
    res = receive(inbox, f'{name} {SHA}', BODY)
    assert res.returncode == 2
    assert listing(inbox) == []


@pytest.mark.parametrize('sha', [SHA.upper(), SHA[:-1], SHA + '0', 'g' * 64, '', '$(id)'])
def test_bad_sha_format_rejected(inbox, sha):
    res = receive(inbox, f'{NAME} {sha}', BODY)
    assert res.returncode == 2
    assert listing(inbox) == []


@pytest.mark.parametrize('command', [
    None, '', NAME, f'{NAME} {SHA} extra', f'{NAME}  {SHA}', f' {NAME} {SHA}', f'{NAME} {SHA} ',
    f'{NAME}\t{SHA}', f'{NAME} {SHA};touch pwned', f'{NAME} {SHA} && touch pwned',
    f'$(touch pwned) {SHA}', f'`touch pwned` {SHA}', f'{NAME} {SHA}|sh', 'sh -i', 'rsync --server .',
])
def test_wrong_arg_shapes_and_shell_metachars_rejected(inbox, tmp_path, command):
    res = receive(inbox, command, BODY)
    assert res.returncode == 2
    assert listing(inbox) == []
    assert not (tmp_path / 'pwned').exists() and not (inbox / 'pwned').exists()


def test_sha_mismatch_leaves_nothing(inbox):
    res = receive(inbox, f'{NAME} {"0" * 64}', BODY)
    assert res.returncode == 4
    assert listing(inbox) == []


def test_empty_stdin_rejected(inbox):
    empty = hashlib.sha256(b'').hexdigest()
    res = receive(inbox, f'{NAME} {empty}', b'')
    assert res.returncode == 6
    assert listing(inbox) == []


def test_size_limit_is_exactly_5_mib(inbox):
    limit = b'a' * (5 * 1024 * 1024)
    res = receive(inbox, f'{NAME} {hashlib.sha256(limit).hexdigest()}', limit)
    assert res.returncode == 0, res.stderr
    over = limit + b'a'
    name2 = 'x-posts-20261210T0800Z.json'
    res = receive(inbox, f'{name2} {hashlib.sha256(over).hexdigest()}', over)
    assert res.returncode == 5
    assert listing(inbox) == [NAME]


def test_symlinked_target_name_is_not_followed(inbox, tmp_path):
    victim = tmp_path / 'victim'
    victim.write_bytes(b'keep')
    (inbox / NAME).symlink_to(victim)
    res = receive(inbox, f'{NAME} {SHA}', BODY)
    assert res.returncode == 3
    assert victim.read_bytes() == b'keep'
    assert sorted(listing(inbox)) == [NAME]


def test_inbox_symlink_refused(tmp_path, inbox):
    link = tmp_path / 'link'
    link.symlink_to(inbox)
    res = receive(link, f'{NAME} {SHA}', BODY)
    assert res.returncode == 1
    assert listing(inbox) == []


def test_relative_or_missing_inbox_argument_refused(inbox):
    env = {'PATH': '/usr/bin:/bin', 'SSH_ORIGINAL_COMMAND': f'{NAME} {SHA}'}
    for argv in ([], ['x-inbox'], [str(inbox), 'extra']):
        res = subprocess.run([sys.executable, '-I', '-S', str(RECEIVER), *argv],
                             input=BODY, capture_output=True, env=env, timeout=30)
        assert res.returncode == 1
    assert listing(inbox) == []


def test_receiver_is_python310_compatible_and_has_isolated_shebang():
    text = RECEIVER.read_text(encoding='utf-8')
    assert text.startswith('#!/usr/bin/python3 -IS\n')
    import ast
    ast.parse(text, feature_version=(3, 10))


def test_setup_and_pull_scripts_parse():
    for script in (SETUP, PULL):
        subprocess.run(['/bin/sh', '-n', str(script)], check=True)


def test_setup_pubkey_pattern_accepts_writer_key_and_rejects_options():
    text = SETUP.read_text(encoding='utf-8')
    pattern = re.search(r"grep -Eq '([^']+)'", text).group(1)
    keys = ROOT / 'deploy' / 'x-inbox-keys'
    good = (keys / 'writer-grok-box.pub').read_text(encoding='utf-8').strip()
    assert good.endswith(' grok-box-x-inbox-do-writer')
    for path in (keys / 'writer-grok-box.pub', keys / 'reader-mini.pub'):
        assert re.fullmatch(pattern.replace('^', '').replace('$', ''), path.read_text(encoding='utf-8').strip())
    for bad in ('command="sh" ' + good, good + ' extra', 'ssh-rsa AAAA x', good.replace('ed25519 A', 'ed25519 \nA')):
        assert not re.fullmatch(pattern.replace('^', '').replace('$', ''), bad)


def test_setup_forced_commands_and_retention():
    text = SETUP.read_text(encoding='utf-8')
    assert 'restrict,command=\\"$RECEIVER $INBOX\\" $writer' in text
    assert 'restrict,command=\\"/usr/bin/rrsync -ro $INBOX\\" $reader' in text
    assert "-name 'x-posts-*.json' -mtime +30 -delete" in text
    assert '-m 2750 "$INBOX"' in text


COPY = ROOT / 'tools' / 'x_inbox_copy.py'


def copy(stage, dest, *extra):
    return subprocess.run([sys.executable, '-I', str(COPY), str(stage), str(dest), *extra],
                          capture_output=True, env={'PATH': '/usr/bin:/bin'}, timeout=30)


@pytest.fixture
def stage_dest(tmp_path):
    stage, dest = tmp_path / 'stage', tmp_path / 'x-inbox'
    stage.mkdir()
    dest.mkdir()
    return stage, dest


def test_copy_adds_only_missing_packages_and_never_overwrites(stage_dest):
    stage, dest = stage_dest
    (stage / NAME).write_bytes(BODY)
    os.utime(stage / NAME, (1_700_000_000, 1_700_000_000))
    other = 'x-posts-20261210T0800Z.json'
    (stage / other).write_bytes(b'{"from": "do"}')
    (dest / other).write_bytes(b'LOCAL-ORIGINAL')
    res = copy(stage, dest)
    assert res.returncode == 0, res.stderr
    assert res.stdout == b'new=1 failed=0 total=2\n'
    assert (dest / NAME).read_bytes() == BODY
    assert (dest / other).read_bytes() == b'LOCAL-ORIGINAL'
    assert stat.S_IMODE((dest / NAME).stat().st_mode) == 0o644
    assert int((dest / NAME).stat().st_mtime) == 1_700_000_000
    assert listing(dest) == sorted([NAME, other])  # no temp leftovers
    again = copy(stage, dest)
    assert again.returncode == 0 and again.stdout == b'new=0 failed=0 total=2\n'


def test_copy_ignores_other_names_dotfiles_and_subdirectories(stage_dest):
    stage, dest = stage_dest
    for name in ('.x-posts-20261210T0700Z.json.123.tmp', 'notes.txt', 'x-posts-20261210T0730Z.json',
                 'x-posts-20261210T0700Z.json.tmp'):
        (stage / name).write_bytes(BODY)
    res = copy(stage, dest)
    assert res.returncode == 0, res.stderr
    assert listing(dest) == []
    (stage / 'x-posts-20261210T0900Z.json').mkdir()  # rsync never makes one; if it exists, fail loudly
    res = copy(stage, dest)
    assert res.returncode == 1 and b'new=0 failed=1' in res.stdout
    assert listing(dest) == []


def test_copy_refuses_symlinks_empty_and_oversized(stage_dest, tmp_path):
    stage, dest = stage_dest
    secret = tmp_path / 'secret'
    secret.write_bytes(b'not a package')
    (stage / 'x-posts-20261210T0100Z.json').symlink_to(secret)
    (stage / 'x-posts-20261210T0200Z.json').write_bytes(b'')
    (stage / 'x-posts-20261210T0300Z.json').write_bytes(b'a' * (5 * 1024 * 1024 + 1))
    (stage / 'x-posts-20261210T0400Z.json').write_bytes(b'a' * (5 * 1024 * 1024))
    res = copy(stage, dest)
    assert res.returncode == 1
    assert b'new=1 failed=3' in res.stdout
    assert listing(dest) == ['x-posts-20261210T0400Z.json']


def test_copy_dry_run_writes_nothing(stage_dest):
    stage, dest = stage_dest
    (stage / NAME).write_bytes(BODY)
    res = copy(stage, dest, '--dry-run')
    assert res.returncode == 0
    assert f'would copy {NAME}'.encode() in res.stdout
    assert listing(dest) == []


def test_copy_skips_missing_or_symlinked_destination_without_creating_it(stage_dest, tmp_path):
    stage, dest = stage_dest
    (stage / NAME).write_bytes(BODY)
    missing = tmp_path / 'not-mounted' / 'x-inbox'
    res = copy(stage, missing)
    assert res.returncode == 0 and b'skip' in res.stderr
    assert not missing.parent.exists()
    link = tmp_path / 'link'
    link.symlink_to(dest)
    res = copy(stage, link)
    assert res.returncode == 0 and b'skip' in res.stderr
    assert listing(dest) == []


def test_pull_fails_fast_without_key_and_touches_nothing(tmp_path):
    dest = tmp_path / 'x-inbox'
    dest.mkdir()
    for extra in ([], ['--dest', str(dest)]):
        res = subprocess.run(['/bin/sh', str(PULL), *extra], capture_output=True,
                             env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path)}, timeout=30)
        assert res.returncode == 1
        assert b'key not readable' in res.stderr
    assert listing(dest) == []
    assert not (tmp_path / 'projects').exists()


@pytest.mark.parametrize('bad_stage', [
    '/Volumes',
    '/Volumes/kwin_SSD/Development/shiguang-data/x-inbox',
    '//Volumes/kwin_SSD/Development/shiguang-data/x-inbox',
    '///volumes/kwin_SSD/x-inbox-stage',
    '/VOLUMES/资料盘/x-inbox-stage',
    '/System/Volumes/Data/Volumes/kwin_SSD/x-inbox',
    '/system/volumes/data/volumes/资料盘',
    '/Users/kwin/../../Volumes/kwin_SSD/x-inbox-stage',
    'relative/x-inbox-stage',
])
def test_pull_refuses_external_volume_or_parent_traversal_stage(tmp_path, bad_stage):
    res = subprocess.run(
        ['/bin/sh', str(PULL)],
        capture_output=True,
        env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path), 'X_INBOX_PULL_STAGE': bad_stage},
        timeout=30,
    )
    assert res.returncode == 1
    assert b'internal disk' in res.stderr or b'normalized absolute path' in res.stderr
    assert not (tmp_path / 'projects').exists()


def test_pull_allows_production_default_0755_and_rejects_0777_symlink_and_wrong_dev_without_deleting_old_files(tmp_path):
    home = tmp_path.resolve() / 'home'
    stage = home / 'projects' / 'shiguang-news-publish' / 'x-inbox-stage'
    stage.mkdir(parents=True, mode=0o755)
    for p in (home, home / 'projects', home / 'projects' / 'shiguang-news-publish', stage):
        p.chmod(0o755)
    key = tmp_path / 'dummy.key'
    key.write_text('not-a-real-key\n', encoding='utf-8')
    base_env = {
        'PATH': '/usr/bin:/bin',
        'HOME': str(home),
        'X_INBOX_PULL_KEY': str(key),
    }

    # 1) Production default 0755 passes --check-only cleanly.
    ok_res = subprocess.run(['/bin/sh', str(PULL), '--check-only'], capture_output=True, env=base_env, timeout=30)
    assert ok_res.returncode == 0, ok_res.stderr
    assert b'x-inbox-pull check ok' in ok_res.stdout

    # 2) 0777 / 0775 stage is rejected and an old 45-day package inside is never deleted.
    old_pkg = stage / 'x-posts-20261001T0000Z.json'
    old_pkg.write_bytes(BODY)
    old_ts = 1_700_000_000
    os.utime(old_pkg, (old_ts, old_ts))
    for bad_mode in (0o777, 0o775):
        stage.chmod(bad_mode)
        try:
            bad_res = subprocess.run(['/bin/sh', str(PULL)], capture_output=True, env=base_env, timeout=30)
            assert bad_res.returncode == 1
            assert b'group/other writable' in bad_res.stderr
            assert old_pkg.is_file()
        finally:
            stage.chmod(0o755)

    # 3) Ancestor symlink (HOME/projects -> external dir with 45-day old package) rejected, old file preserved.
    ext = tmp_path.resolve() / 'fake-external-ssd'
    ext_stage = ext / 'shiguang-news-publish' / 'x-inbox-stage'
    ext_stage.mkdir(parents=True, mode=0o755)
    ext_old = ext_stage / 'x-posts-20261001T0000Z.json'
    ext_old.write_bytes(BODY)
    os.utime(ext_old, (old_ts, old_ts))
    home_link = tmp_path.resolve() / 'home-link'
    home_link.mkdir(mode=0o755)
    (home_link / 'projects').symlink_to(ext)
    link_res = subprocess.run(
        ['/bin/sh', str(PULL)],
        capture_output=True,
        env={**base_env, 'HOME': str(home_link)},
        timeout=30,
    )
    assert link_res.returncode == 1
    assert b'symlink forbidden' in link_res.stderr
    assert ext_old.is_file()

    # 4) Different st_dev (external mount without symlink) rejected, old file preserved.
    stub_bin = tmp_path.resolve() / 'stub-bin'
    stub_bin.mkdir(mode=0o755)
    stat_stub = stub_bin / 'stat'
    stat_stub.write_text(
        f'#!/bin/sh\n'
        f'last=""\n'
        f'for a in "$@"; do last="$a"; done\n'
        f'if [ "$last" = "{stage}" ]; then\n'
        f'    echo "999999 $(id -u) 755"\n'
        f'    exit 0\n'
        f'fi\n'
        f'exec /usr/bin/stat "$@"\n',
        encoding='utf-8',
    )
    stat_stub.chmod(0o755)
    dev_res = subprocess.run(
        ['/bin/sh', str(PULL)],
        capture_output=True,
        env={**base_env, 'PATH': f'{stub_bin}:/usr/bin:/bin'},
        timeout=30,
    )
    assert dev_res.returncode == 1
    assert b'different device' in dev_res.stderr
    assert old_pkg.is_file()


def test_pull_default_mode_does_not_require_python_or_copy(tmp_path):
    key = tmp_path / 'dummy.key'
    key.write_text('not-a-real-key\n', encoding='utf-8')
    target = tmp_path / 'real-stage'
    target.mkdir()
    stage_link = tmp_path / 'stage-link'
    stage_link.symlink_to(target)
    base_env = {
        'PATH': '/usr/bin:/bin',
        'HOME': str(tmp_path),
        'X_INBOX_PULL_KEY': str(key),
        'X_INBOX_PULL_STAGE': str(stage_link),
        'X_INBOX_PULL_PYTHON': str(tmp_path / 'missing-python3'),
    }
    # Default mode skips PYTHON/COPY checks and proceeds to stage validation.
    default_res = subprocess.run(['/bin/sh', str(PULL)], capture_output=True, env=base_env, timeout=30)
    assert default_res.returncode == 1
    assert b'symlink forbidden' in default_res.stderr
    assert b'python not executable' not in default_res.stderr

    # Explicit --dest still enforces PYTHON availability before running rsync/copy.
    dest = tmp_path / 'mirror-dest'
    dest.mkdir()
    dest_res = subprocess.run(
        ['/bin/sh', str(PULL), '--dest', str(dest)],
        capture_output=True,
        env=base_env,
        timeout=30,
    )
    assert dest_res.returncode == 1
    assert b'python not executable' in dest_res.stderr


@pytest.mark.parametrize('args', [['--dest'], ['--dest', '']])
def test_pull_rejects_missing_or_empty_dest_value(tmp_path, args):
    res = subprocess.run(['/bin/sh', str(PULL), *args], capture_output=True,
                         env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path)}, timeout=30)
    assert res.returncode == 2
    assert b'missing value for --dest' in res.stderr


def test_pull_defaults_to_internal_stage_without_external_volume():
    text = PULL.read_text(encoding='utf-8')
    assert 'DEST=\n' in text
    assert '/Volumes/kwin_SSD' not in text
    assert 'STAGE=${X_INBOX_PULL_STAGE:-$BASE/x-inbox-stage}' in text
    assert '"$REMOTE:./" "$STAGE/"' in text
    assert 'PYTHON=${X_INBOX_PULL_PYTHON:-$BASE/venv/bin/python3}' in text
    assert 'find -P "$STAGE" -xdev -maxdepth 1' in text and 'find "$DEST"' not in text


def test_pull_never_deletes_or_overwrites_flags():
    text = PULL.read_text(encoding='utf-8')
    # -r is required: without it rsync skips the remote "./" directory and pulls nothing.
    assert '-rt --ignore-existing' in text
    assert '--delete' not in text and '--remove-source-files' not in text
    assert "--exclude='.*' --include='x-posts-*.json' --exclude='*'" in text
    assert 'StrictHostKeyChecking=yes' in text and 'BatchMode=yes' in text


def test_pull_plist_runs_at_55_after_box_and_before_publish():
    raw = PLIST.read_text(encoding='utf-8')
    assert '/Volumes/kwin_SSD' not in raw
    data = plistlib.loads(PLIST.read_bytes())
    assert data['Label'] == 'local.shiguang.x-inbox-pull'
    assert data['StartCalendarInterval'] == {'Minute': 55}
    assert data['ProgramArguments'] == [
        '/bin/sh',
        '/Users/kwin/projects/shiguang-news-publish/x-inbox-pull.sh',
    ]
    assert '--dest' not in data['ProgramArguments']
    assert data['UserName'] == 'kwin'
    assert data['RunAtLoad'] is True
