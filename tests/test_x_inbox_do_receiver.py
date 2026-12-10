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


def test_pull_skips_when_destination_missing_without_creating_it(tmp_path):
    dest = tmp_path / 'not-mounted' / 'x-inbox'
    res = subprocess.run(['/bin/sh', str(PULL), '--dest', str(dest)], capture_output=True,
                         env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path)}, timeout=30)
    assert res.returncode == 0
    assert b'skip' in res.stderr
    assert not dest.parent.exists()


def test_pull_never_deletes_or_overwrites_flags():
    text = PULL.read_text(encoding='utf-8')
    # -r is required: without it rsync skips the remote "./" directory and pulls nothing.
    assert '-rt --ignore-existing' in text
    assert '--delete' not in text and '--remove-source-files' not in text
    assert "--exclude='.*' --include='x-posts-*.json' --exclude='*'" in text
    assert 'StrictHostKeyChecking=yes' in text and 'BatchMode=yes' in text


def test_pull_plist_runs_at_55_after_box_and_before_publish():
    data = plistlib.loads(PLIST.read_bytes())
    assert data['Label'] == 'local.shiguang.x-inbox-pull'
    assert data['StartCalendarInterval'] == {'Minute': 55}
    assert data['ProgramArguments'][0] == '/bin/sh'
    # LaunchDaemon as kwin: a GUI LaunchAgent is denied /Volumes/kwin_SSD by TCC.
    assert data['UserName'] == 'kwin'
    assert data['RunAtLoad'] is True
