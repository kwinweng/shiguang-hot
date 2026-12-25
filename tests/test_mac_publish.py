"""Offline publication exercises real Git, the packer and the receiver."""
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which('git')
FLOCK = shutil.which('flock')

PIPELINE = '''\
import json, shutil, sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
with sqlite3.connect('tg.db') as db:
    db.execute("insert or ignore into messages values ('old-pipeline')")
    if Path('.git/extra-row').exists():
        db.execute("insert or ignore into messages values (?)", (Path('.git/extra-row').read_text(),))
site = Path('site')
shutil.copytree('packed-fixture', site, dirs_exist_ok=True)
now = datetime.now(timezone.utc)
day = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
(site / 'data/live.json').write_text(json.dumps(dict(updated=now.isoformat(),
    sample=Path('.git/reject-candidate').exists(), messages=[dict(id='fixture')])))
'''

INGEST = '''\
import json, sqlite3, sys
from pathlib import Path
with sqlite3.connect('tg.db') as db:
    db.execute("insert or ignore into messages values ('after-rebang-ingest')")
Path(sys.argv[sys.argv.index('--out') + 1]).write_text('{}')
'''

BLOGGERS = '''\
import json, os
from pathlib import Path
Path('.git/bloggers-env.json').write_text(json.dumps(
    {key: os.environ.get(key) for key in ('REBANG_WEIBO_COOKIE', 'REBANG_WEREAD_SESSION')}))
'''

SITE = '''\
import json, os, sys
from pathlib import Path
out = Path(sys.argv[sys.argv.index('--out') + 1])
(out / 'data').mkdir(parents=True)
(out / 'index.html').write_text('<h1>New public site</h1>')
(out / 'data/meta.json').write_text(json.dumps(dict(fixture=False, counts=dict(news=1))))
index = out / 'data/search-index.json'
mode = Path('.git/candidate-search-mode')
mode = mode.read_text() if mode.exists() else 'regular'
(Path('site') / '.gitattributes').unlink(missing_ok=True)
if mode == 'regular':
    index.write_bytes(b'{"items":[]}')
elif mode == 'empty':
    index.touch()
elif mode == 'symlink':
    index.symlink_to('meta.json')
elif mode == 'export-ignore':
    index.write_bytes(b'{"items":[]}')
    (Path('site') / '.gitattributes').write_text('rebang/data/search-index.json export-ignore\\n')
elif mode == 'export-subst':
    index.write_bytes(b'{"items":[],"fixture":"$Format:%H$"}')
    (Path('site') / '.gitattributes').write_text('rebang/data/search-index.json export-subst\\n')
if baseline := os.environ.get('REBANG_VERIFIED_SEARCH_BASELINE'):
    Path('.git/search-baseline.path').write_text(baseline)
    Path('.git/search-baseline.bytes').write_bytes(Path(baseline).read_bytes())
if Path('.git/leave-journal').exists():
    Path('tg.db-journal').touch()
'''


@unittest.skipUnless(FLOCK, 'flock is required by the Mac publisher')
class MacPublishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mac-publish-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.checkout = self.root / 'checkout'
        self.remote = self.root / 'remote.git'
        self.state = self.checkout / '.git/mac-publish'
        self.checkout.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        (self.bin / 'flock').symlink_to(FLOCK)
        (self.bin / 'python3').symlink_to(sys.executable)
        self.plist = plistlib.loads((ROOT / 'tools/mac_publish.launchd.plist.example').read_bytes())
        self.assertEqual(self.plist['StartCalendarInterval'], {'Minute': 5})
        self.assertNotIn('RunAtLoad', self.plist)
        self.assertTrue(all(Path(p).is_absolute() for p in self.plist['EnvironmentVariables']['PATH'].split(':')))
        self.assertTrue(Path(self.plist['EnvironmentVariables']['BOX_PYTHON']).is_absolute())
        # Fill the template with this dedicated checkout's absolute paths. No GUI session env.
        self.plist['EnvironmentVariables'].update(PATH=f'{self.bin}:/usr/bin:/bin',
                                                   BOX_PYTHON=sys.executable, HOME=str(self.root))
        self.plist['WorkingDirectory'] = str(self.checkout)
        self.env = self.plist['EnvironmentVariables']
        self.git('init', '--bare', str(self.remote))
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@localhost')
        self.git('remote', 'add', 'origin', self.remote.as_uri())
        (self.checkout / 'public-feeds').mkdir()
        (self.checkout / 'public-feeds/.gitkeep').touch()
        shutil.copyfile(ROOT / '.gitignore', self.checkout / '.gitignore')
        with sqlite3.connect(self.checkout / 'tg.db') as db:
            db.execute('create table messages (id text primary key)')
        self.git('add', '.')
        self.git('commit', '-m', 'Main baseline')
        self.git('push', 'origin', 'main')
        self.git('checkout', '-b', 'code')
        for directory, names in (('tools', ('mac_publish.py', 'mac_publish.sh', 'publish_pages.sh',
                                           'rebang_refresh.sh', 'write_build_info.py')),
                                 ('deploy', ('news-sync.sh',))):
            (self.checkout / directory).mkdir()
            for name in names:
                shutil.copyfile(ROOT / directory / name, self.checkout / directory / name)
        (self.checkout / 'pipeline.py').write_text(PIPELINE)
        # The publisher takes the account home from the user database, not HOME; point it at a fixture home.
        self.account = self.root / 'account'
        self.account.mkdir(mode=0o755)
        helper = (ROOT / 'rebang/private_file.py').read_text()
        real_home = '    return pwd.getpwuid(os.getuid()).pw_dir\n'
        self.assertIn(real_home, helper)
        (self.checkout / 'rebang').mkdir()
        (self.checkout / 'rebang/private_file.py').write_text(helper.replace(real_home, f'    return {str(self.account)!r}\n'))
        for name, program in (('tgmeta', ''), ('hotsearch', ''), ('bloggers', BLOGGERS), ('ingest', INGEST), ('site', SITE)):
            module = self.checkout / 'rebang' / name
            module.mkdir(parents=True)
            (module / '__main__.py').write_text(program)
        self.site_fixture = self.checkout / 'packed-fixture'
        self.make_site(self.site_fixture)
        self.git('add', '.')
        self.git('commit', '-m', 'Pinned publisher')
        self.git('checkout', '--detach')
        self.code = self.git('rev-parse', 'HEAD')
        # Production main contains the running code; data commits sit on top of it.
        self.git('push', 'origin', 'HEAD:refs/heads/main')
        self.plist['ProgramArguments'][1] = str(self.checkout / 'tools/mac_publish.sh')
        self.plist['ProgramArguments'][3] = self.code
        baseline = self.root / 'baseline'
        self.make_site(baseline)
        self.git('-C', str(baseline), 'init', '-b', 'gh-pages')
        self.git('-C', str(baseline), 'add', '.')
        self.git('-C', str(baseline), '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost',
                 'commit', '-m', 'Pages baseline')
        self.git('-C', str(baseline), 'push', self.remote.as_uri(), 'gh-pages')
        self.before = self.heads()

    def make_site(self, site):
        (site / 'data').mkdir(parents=True)
        (site / 'archive/data').mkdir(parents=True)
        now = datetime.now(timezone.utc)
        for offset in (0, 1):  # Leave the fixture valid even if a run crosses midnight in Beijing.
            day = (now.astimezone(timezone(timedelta(hours=8))) - timedelta(days=offset)).date().isoformat()
            record = dict(uid='item', source='world', day=day, html='<article>Story</article>')
            raw = json.dumps(dict(schema=3, scope='public', day=day, items=[record])).encode()
            (site / f'archive/data/{day}.json').write_bytes(raw)
            (site / f'archive/{day}.html').write_text('<body data-bookmark-scope="public">'
                                                    '<div id="news-fallback">' + record['html'] + '</div>')
        manifest = dict(schema=3, scope='public', days={p.stem: dict(version=hashlib.sha256(p.read_bytes()).hexdigest())
                                                       for p in (site / 'archive/data').glob('*.json')})
        (site / 'archive/manifest.json').write_text(json.dumps(manifest))
        (site / 'index.html').write_text('<body data-bookmark-scope="public">Site</body>')
        for i in range(95):
            (site / f'asset-{i}.css').write_text('/* fixture */')

    def git(self, *args, binary=False):
        result = subprocess.run([GIT, *args], cwd=self.checkout, env=self.env, check=True, capture_output=True)
        return result.stdout if binary else result.stdout.decode().strip()

    def heads(self):
        return tuple(self.git('--git-dir', str(self.remote), 'rev-parse', branch) for branch in ('main', 'gh-pages'))

    def cycle(self, env=None):
        return subprocess.run(self.plist['ProgramArguments'], cwd=self.plist['WorkingDirectory'],
                              env=self.env if env is None else env, timeout=30, capture_output=True, text=True)

    def install_hook(self, name, script):
        hook = self.remote / 'hooks' / name
        hook.write_text('#!/bin/sh\nset -eu\n' + script + '\n')
        hook.chmod(0o755)

    def remote_git(self, *args, index=None, input=None):
        env = dict(self.env, GIT_INDEX_FILE=str(index)) if index else self.env
        result = subprocess.run([GIT, '--git-dir', str(self.remote), '-c', 'user.name=Other', '-c',
                                 'user.email=other@localhost', *args], env=env, check=True,
                                capture_output=True, input=input)
        return result.stdout.decode().strip()

    def remote_commit(self, parent, entries, message='Merge docs change', update=True):
        """Someone else's commit on top of parent; entries map path -> (mode, bytes or blob id)."""
        index = self.root / 'other-index'
        self.remote_git('read-tree', parent, index=index)
        for path, (mode, data) in entries.items():
            blob = self.remote_git('hash-object', '-w', '--stdin', input=data) if isinstance(data, bytes) else data
            self.remote_git('update-index', '--add', '--cacheinfo', f'{mode},{blob},{path}', index=index)
        tree = self.remote_git('write-tree', index=index)
        index.unlink()
        commit = self.remote_git('commit-tree', tree, '-p', parent, '-m', message)
        if update:
            self.remote_git('update-ref', 'refs/heads/main', commit)
        return commit

    def docs_merge(self, parent, update=True):
        return self.remote_commit(parent, {'docs/note.md': ('100644', b'docs only\n')}, update=update)

    def on_first(self, command, script):
        """Wrap git: the first `git <command>` runs script first (exec real git unless it exits)."""
        wrapper = self.bin / 'git'
        wrapper.write_text(f'''#!/bin/sh
set -eu
if [ "$1" = {command} ] && [ ! -e '{self.root}/fired' ]; then
    touch '{self.root}/fired'
    {script}
fi
exec '{GIT}' "$@"
''')
        wrapper.chmod(0o755)

    def checkpoint(self):
        return json.loads((self.state / 'refs.json').read_text())

    def assert_halted(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.state / 'HALT').is_file(), result.stdout + result.stderr)
        self.assertIn('HALT exists', self.cycle().stderr)

    def assert_skipped(self, result):
        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
        self.assertIn('Mac publish skipped', result.stderr)
        self.assertFalse((self.state / 'HALT').exists())

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('validation=passed', result.stdout)
        self.assertIn('dry_run=true target_unchanged=true', result.stdout)
        self.assertIn('published main=', result.stdout)
        self.assertFalse((self.state / 'HALT').exists())

    def public_baseline_fixture(self, *, parent_index, public_index, status=200, curl_exit=0, curl_exits=None, gzip_bomb=False):
        # Only the URL reported to the publisher changes. All Git I/O stays on the bare fixture;
        # all HTTP I/O is handled by the fixture command. No real collectors are installed here.
        wrapper = self.bin / 'git'
        wrapper.write_text(f'''#!/bin/sh
if [ "$1 $2" = 'remote get-url' ]; then
    printf '%s\\n' 'https://fixture.invalid/repo'
    exit 0
fi
exec '{GIT}' "$@"
''')
        wrapper.chmod(0o755)
        meta = b'{"fixture":false,"counts":{"news":1}}\n'
        files = {'rebang/data/meta.json': ('100644', meta)}
        if parent_index is not None:
            files['rebang/data/search-index.json'] = parent_index
        pages = self.remote_commit(self.before[1], files, message='Receiver baseline', update=False)
        self.remote_git('update-ref', 'refs/heads/gh-pages', pages)
        self.before = self.heads()
        (self.root / 'meta.json').write_bytes(meta)
        (self.root / 'search-index.json').write_bytes(public_index)
        calls_log = self.root / 'curl-calls.jsonl'
        calls_log.unlink(missing_ok=True)
        exits = list(curl_exits) if curl_exits is not None else [curl_exit]
        bomb_path = self.root / 'search-bomb.gz'
        if gzip_bomb:
            bomb_path.write_bytes(gzip.compress(b'0' * (8 * 1024 * 1024)))
        curl = self.bin / 'curl'
        curl.write_text(f'''#!{sys.executable}
import fcntl, gzip, json, pathlib, sys
with open('.git/mac-publish/lock') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    else:
        sys.exit('public baseline read outside the publish lock')
args = sys.argv[1:]
name = args[-1].removeprefix('https://news.kwinweng.com/data/')
if name not in ('meta.json', 'search-index.json'):
    sys.exit('unexpected public URL')
log = pathlib.Path({str(calls_log)!r})
prior = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
attempt = sum(1 for entry in prior if entry['name'] == name)
with log.open('a') as stream:
    stream.write(json.dumps({{'name': name, 'args': args}}) + '\\n')
if name == 'search-index.json' and {gzip_bomb!r}:
    with gzip.open({str(bomb_path)!r}, 'rb') as gz:
        while chunk := gz.read(65536):
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
    sys.stdout.buffer.write(b'200')
    sys.stdout.buffer.flush()
    sys.exit(0)
body = pathlib.Path({str(self.root)!r}, name).read_bytes()
if '--output' in args:
    pathlib.Path(args[args.index('--output') + 1]).write_bytes(body)
else:
    sys.stdout.buffer.write(body)
if '--write-out' in args:
    code = 200 if name == 'meta.json' else {status}
    sys.stdout.buffer.write(str(code).encode('ascii'))
sys.stdout.buffer.flush()
if name == 'search-index.json':
    exits = {exits!r}
    sys.exit(exits[attempt] if attempt < len(exits) else exits[-1])
''')
        curl.chmod(0o755)

    def curl_calls(self, name=None):
        log = self.root / 'curl-calls.jsonl'
        if not log.exists():
            return []
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        return [e['args'] for e in entries if name is None or e['name'] == name]

    def test_verified_public_search_baseline_reaches_build_but_not_packed_output(self):
        index_bytes = b'{"items":[{"id":"previous"}]}\r\n'
        self.public_baseline_fixture(parent_index=('100644', index_bytes), public_index=index_bytes)
        result = self.cycle(env=dict(self.env, REBANG_VERIFIED_SEARCH_BASELINE='/untrusted'))
        self.assert_success(result)
        self.assertIn(f'public_baseline_search_sha256={hashlib.sha256(index_bytes).hexdigest()}', result.stdout)
        self.assertEqual((self.checkout / '.git/search-baseline.bytes').read_bytes(), index_bytes)
        path = Path((self.checkout / '.git/search-baseline.path').read_text())
        self.assertTrue(path.is_relative_to(self.state))
        self.assertFalse(path.exists())
        self.assertEqual(self.git('--git-dir', str(self.remote), 'show',
                                  'gh-pages:rebang/data/search-index.json', binary=True), b'{"items":[]}')
        self.assertNotIn('verified-search-baseline', self.git('--git-dir', str(self.remote), 'ls-tree',
                                                           '-r', '--name-only', 'gh-pages'))

    def assert_search_baseline_failure(self, parent_index, public_index, diagnostic, **response):
        self.public_baseline_fixture(parent_index=parent_index, public_index=public_index, **response)
        before_db = (self.checkout / 'tg.db').read_bytes()
        updated_db = self.root / 'updated.db'
        updated_db.write_bytes(before_db)
        with sqlite3.connect(updated_db) as db:
            db.execute("insert into messages values ('remote-only')")
        self.remote_commit(self.before[0], {'tg.db': ('100644', updated_db.read_bytes())})
        self.before = self.heads()
        result = self.cycle()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('Mac publish failed:', result.stderr)
        self.assertIn(diagnostic, result.stderr)
        self.assertEqual(self.heads(), self.before)
        self.assertFalse((self.state / 'refs.json').exists())
        self.assertFalse((self.state / 'HALT').exists())
        self.assertNotIn('source_credentials=', result.stdout)
        self.assertFalse((self.checkout / 'site-v11').exists())
        self.assertEqual((self.checkout / 'tg.db').read_bytes(), before_db)
        self.assertNotIn('public_baseline_search_sha256=', result.stdout)

    def test_public_search_index_rejects_even_whitespace_only_difference(self):
        self.assert_search_baseline_failure(('100644', b'{"items":[]}\n'), b'{"items":[]}',
                                            'public data/search-index.json differs')

    def test_public_search_index_requires_parent_file(self):
        self.assert_search_baseline_failure(None, b'{"items":[]}', 'Pages parent search index')

    def test_public_search_index_rejects_symlink_blob(self):
        self.assert_search_baseline_failure(('120000', b'target'), b'target', 'Pages parent search index')

    def test_public_search_index_rejects_empty_blob(self):
        self.assert_search_baseline_failure(('100644', b''), b'', 'Pages parent search index')

    def test_public_search_index_rejects_non_200_even_if_body_matches(self):
        self.assert_search_baseline_failure(('100644', b'{"items":[]}'), b'{"items":[]}',
                                            'public data/search-index.json returned HTTP 206', status=206)

    def test_public_search_index_rejects_failed_download_even_if_body_matches(self):
        self.assert_search_baseline_failure(('100644', b'{"items":[]}'), b'{"items":[]}',
                                            'cannot fetch public data/search-index.json', curl_exit=28)
        self.assertEqual(len(self.curl_calls('search-index.json')), 3)

    def test_public_search_curl_flags_and_meta_timeout_unchanged(self):
        index_bytes = b'{"items":[{"id":"previous"}]}\n'
        self.public_baseline_fixture(parent_index=('100644', index_bytes), public_index=index_bytes)
        self.assert_success(self.cycle())
        meta_calls = self.curl_calls('meta.json')
        search_calls = self.curl_calls('search-index.json')
        self.assertEqual(len(meta_calls), 1)
        self.assertEqual(len(search_calls), 1)
        meta_args, search_args = meta_calls[0], search_calls[0]
        self.assertEqual(meta_args[meta_args.index('--max-time') + 1], '20')
        self.assertNotIn('--compressed', meta_args)
        self.assertIn('--compressed', search_args)
        self.assertEqual(search_args[search_args.index('--connect-timeout') + 1], '15')
        self.assertEqual(search_args[search_args.index('--max-time') + 1], '60')
        self.assertNotIn('--max-filesize', search_args)
        self.assertNotIn('--output', search_args)

    def test_public_search_retries_transient_28_then_succeeds(self):
        index_bytes = b'{"items":[{"id":"retried"}]}\n'
        self.public_baseline_fixture(parent_index=('100644', index_bytes), public_index=index_bytes,
                                     curl_exits=[28, 28, 0])
        result = self.cycle()
        self.assert_success(result)
        self.assertEqual(len(self.curl_calls('search-index.json')), 3)
        self.assertEqual((self.checkout / '.git/search-baseline.bytes').read_bytes(), index_bytes)

    def test_public_search_non_transient_exit_does_not_retry(self):
        self.assert_search_baseline_failure(('100644', b'{"items":[]}'), b'{"items":[]}',
                                            'cannot fetch public data/search-index.json: curl exited 22', curl_exit=22)
        self.assertEqual(len(self.curl_calls('search-index.json')), 1)

    def test_public_search_rejects_oversized_gzip_bomb_without_retry(self):
        self.assert_search_baseline_failure(('100644', b'{"items":[]}'), b'{"items":[]}',
                                            'exceeds expected size', gzip_bomb=True)
        self.assertEqual(len(self.curl_calls('search-index.json')), 1)

    def test_public_search_mismatch_preserves_checkpoint_and_retries_next_round(self):
        index_bytes = b'{"items":[]}\n'
        self.public_baseline_fixture(parent_index=('100644', index_bytes), public_index=b'{"items":[]}')
        self.git('fetch', 'origin', 'gh-pages')
        self.state.mkdir()
        record = self.state / 'refs.json'
        checkpoint = json.dumps(dict(zip(('refs/heads/main', 'refs/heads/gh-pages'), self.before))).encode()
        record.write_bytes(checkpoint)
        result = self.cycle()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('public data/search-index.json differs', result.stderr)
        self.assertEqual(record.read_bytes(), checkpoint)
        self.assertEqual(self.heads(), self.before)
        self.assertFalse((self.state / 'HALT').exists())
        (self.root / 'search-index.json').write_bytes(index_bytes)
        self.assert_success(self.cycle())

    def test_candidate_must_keep_a_nonempty_regular_search_index_for_next_round(self):
        index_bytes = b'{"items":[]}\n'
        self.public_baseline_fixture(parent_index=('100644', index_bytes), public_index=index_bytes)
        self.assert_candidate_search_validation()

    def test_file_remote_requires_same_candidate_search_validation(self):
        self.assert_candidate_search_validation()

    def assert_candidate_search_validation(self):
        for mode in ('export-subst', 'missing', 'empty', 'symlink', 'export-ignore'):
            with self.subTest(mode=mode):
                (self.checkout / '.git/candidate-search-mode').write_text(mode)
                result = self.cycle()
                self.assertEqual(self.heads(), self.before, result.stdout + result.stderr)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('Pages candidate search index', result.stderr)
                self.assertEqual(tuple(self.checkpoint().values()), self.before)
                self.assertFalse((self.state / 'HALT').exists())
        (self.checkout / '.git/candidate-search-mode').unlink()
        self.assert_success(self.cycle())

    def test_file_remote_never_exposes_an_inherited_search_baseline(self):
        self.assert_success(self.cycle(env=dict(self.env, REBANG_VERIFIED_SEARCH_BASELINE='/untrusted')))
        self.assertFalse((self.checkout / '.git/search-baseline.path').exists())

    def test_two_cycles_in_plist_environment_with_pinned_code_and_exact_parent_trees(self):
        index = self.checkout / '.git/index'
        original_index = index.read_bytes()
        result = self.cycle()
        self.assert_success(result)
        main, pages = self.heads()
        self.assertEqual(self.git('rev-parse', f'{main}^'), self.before[0])
        self.assertEqual(self.git('rev-parse', f'{pages}^'), self.before[1])
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', self.before[0], main), 'tg.db')
        prepared = next(part[4:] for line in result.stdout.splitlines() if line.startswith('Pages prepared:')
                        for part in line.split() if part.startswith('sha='))
        self.assertEqual(self.git('rev-parse', f'{pages}^{{tree}}'), self.git('rev-parse', f'{prepared}^{{tree}}'))
        info = json.loads(self.git('show', f'{pages}:build-info.json'))
        db = self.git('show', f'{main}:tg.db', binary=True)
        self.assertEqual(info['database_sha256'], hashlib.sha256(db).hexdigest())
        self.assertEqual(info['source_commit'], self.code)
        self.assertEqual(db, (self.checkout / 'tg.db').read_bytes())
        with sqlite3.connect(self.checkout / 'tg.db') as connection:
            self.assertEqual(connection.execute('select id from messages order by id').fetchall(),
                             [('after-rebang-ingest',), ('old-pipeline',)])
        # No DB change: still a new (empty) data commit, so both refs go into one atomic push.
        self.install_hook('pre-receive', 'while read -r old new ref; do printf "%s %s\\n" "$ref" "$old" >> pushed; done')
        self.assert_success(self.cycle())
        main2, pages2 = self.heads()
        self.assertEqual(self.git('rev-parse', f'{main2}^'), main)
        self.assertEqual(self.git('rev-parse', f'{main2}^{{tree}}'), self.git('rev-parse', f'{main}^{{tree}}'))
        self.assertEqual(self.git('log', '-1', '--format=%s', main2), 'Refresh public collection data')
        self.assertEqual(self.git('rev-parse', f'{pages2}^'), pages)
        self.assertCountEqual((self.remote / 'pushed').read_text().splitlines(),
                              [f'refs/heads/main {main}', f'refs/heads/gh-pages {pages}'])
        self.assertEqual(self.checkpoint(), dict(zip(('refs/heads/main', 'refs/heads/gh-pages'), (main2, pages2))))
        # The empty data commit is recognised as ours next round (no "advanced normally", no HALT).
        third = self.cycle()
        self.assert_success(third)
        self.assertNotIn('main advanced normally', third.stdout)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.code)
        self.assertEqual(index.read_bytes(), original_index)

    def plant(self, home):
        folder = home / '.config/rebang'
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        folder.chmod(0o700)
        cookie = folder / 'weibo-cookie.txt'
        cookie.write_text('secret-not-for-logs')
        cookie.chmod(0o600)
        return cookie

    def test_collectors_get_only_owner_only_credential_paths(self):
        # Even if an old fallback path exists with a valid file, publisher disables credentials via ''.
        stale_fallback = self.state / 'no-source-credentials'
        stale_fallback.mkdir(parents=True, mode=0o700, exist_ok=True)
        (stale_fallback / 'weibo').write_text('decoy-cookie')
        (stale_fallback / 'weibo').chmod(0o600)

        result = self.cycle()
        self.assert_success(result)
        self.assertIn('source_credentials=none', result.stdout)
        seen = json.loads((self.checkout / '.git/bloggers-env.json').read_text())
        self.assertEqual(seen, {'REBANG_WEIBO_COOKIE': '', 'REBANG_WEREAD_SESSION': ''})

        # Files under the inherited HOME (here self.root) are not the account's: still none.
        decoy = self.plant(self.root)
        result = self.cycle(dict(self.env, REBANG_WEREAD_SESSION=str(decoy)))
        self.assert_success(result)
        self.assertIn('source_credentials=none', result.stdout)

        cookie = self.plant(self.account)
        result = self.cycle(dict(self.env, REBANG_WEREAD_SESSION=str(cookie)))
        self.assert_success(result)
        self.assertIn('source_credentials=weibo', result.stdout)
        self.assertNotIn('secret-not-for-logs', result.stdout + result.stderr)
        seen = json.loads((self.checkout / '.git/bloggers-env.json').read_text())
        self.assertEqual(seen, {'REBANG_WEIBO_COOKIE': str(cookie), 'REBANG_WEREAD_SESSION': ''})

    def test_halted_cycle_does_not_report_source_credentials(self):
        self.plant(self.account)
        self.state.mkdir(mode=0o700, exist_ok=True)
        (self.state / 'HALT').write_text('fixture\n')
        result = self.cycle()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('HALT exists', result.stderr)
        self.assertNotIn('source_credentials=', result.stdout)

    def test_initial_checkout_seeds_database_from_fetched_main(self):
        # Move only the fixture remote's main, keeping the publisher's checkout pinned.
        db = self.root / 'newer.db'
        db.write_bytes((self.checkout / 'tg.db').read_bytes())
        with sqlite3.connect(db) as connection:
            connection.execute("insert into messages values ('remote-seed')")
        blob = self.git('--git-dir', str(self.remote), 'hash-object', '-w', str(db))
        self.git('--git-dir', str(self.remote), 'read-tree', 'main')
        self.git('--git-dir', str(self.remote), 'update-index', '--cacheinfo', f'100644,{blob},tg.db')
        tree = self.git('--git-dir', str(self.remote), 'write-tree')
        newer = self.git('--git-dir', str(self.remote), '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost',
                         'commit-tree', tree, '-p', self.before[0], '-m', 'Newer database seed')
        self.git('--git-dir', str(self.remote), 'update-ref', 'refs/heads/main', newer)
        self.assert_success(self.cycle())
        self.assertEqual(self.git('rev-parse', self.heads()[0] + '^'), newer)
        with sqlite3.connect(self.checkout / 'tg.db') as connection:
            self.assertEqual(connection.execute("select count(*) from messages where id='remote-seed'").fetchone(), (1,))

    def test_receiver_rejection_never_pushes(self):
        (self.checkout / '.git/reject-candidate').touch()
        self.install_hook('pre-receive', 'touch push-attempt')
        result = self.cycle()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('REFUSED empty or sample live data', result.stderr)
        self.assertEqual(self.heads(), self.before)
        self.assertFalse((self.remote / 'push-attempt').exists())
        self.assertFalse((self.state / 'HALT').exists())
        (self.checkout / '.git/reject-candidate').unlink()
        self.assert_success(self.cycle())

    def test_atomic_rejection_preserves_both_remote_refs_and_stops_retry(self):
        self.install_hook('pre-receive', 'while read -r old new ref; do printf "%s\\n" "$ref" >> attempts; done')
        self.install_hook('update', '[ "$1" != refs/heads/gh-pages ]')
        result = self.cycle()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('validation=passed', result.stdout)
        self.assertIn('[remote rejected] (atomic push failure)', result.stdout)  # porcelain receipt
        self.assertIn('HALT kept', result.stderr)
        self.assertEqual(self.heads(), self.before)
        self.assertTrue((self.state / 'HALT').exists())
        self.assertNotEqual((self.checkout / 'tg.db').read_bytes(), self.git('show', 'HEAD:tg.db', binary=True))
        attempts = (self.remote / 'attempts').read_text()
        self.assertCountEqual(attempts.splitlines(), ['refs/heads/main', 'refs/heads/gh-pages'])
        self.assertIn('HALT exists', self.cycle().stderr)
        self.assertEqual((self.remote / 'attempts').read_text(), attempts)

    def test_old_box_rewrite_between_preflight_and_push_is_rejected(self):
        replacement = self.git('--git-dir', str(self.remote), '-c', 'user.name=Old box', '-c', 'user.email=fixture@localhost',
                               'commit-tree', self.before[1] + '^{tree}', '-m', 'Unrelated Pages root')
        # Simulate the old box's forced ref update without using a force push anywhere in the tests.
        wrapper = self.bin / 'git'
        wrapper.write_text(f'''#!/bin/sh
set -eu
if [ "$1" = push ]; then
    printf 'one attempt\\n' >> '{self.remote}/races'
    '{GIT}' --git-dir '{self.remote}' update-ref refs/heads/gh-pages '{replacement}'
fi
exec '{GIT}' "$@"
''')
        wrapper.chmod(0o755)
        result = self.cycle()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('validation=passed', result.stdout)
        self.assertEqual(self.heads(), (self.before[0], replacement))
        self.assertTrue((self.state / 'HALT').is_file())
        self.assertIn('HALT exists', self.cycle().stderr)
        self.assertEqual((self.remote / 'races').read_text(), 'one attempt\n')

    def test_second_instance_fails_while_first_holds_lock_through_push(self):
        self.install_hook('pre-receive', 'touch entered\nwhile [ ! -e release ]; do sleep 0.1; done')
        first = subprocess.Popen(self.plist['ProgramArguments'], cwd=self.checkout, env=self.env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            until = time.monotonic() + 15
            while not (self.remote / 'entered').exists() and time.monotonic() < until and first.poll() is None:
                time.sleep(0.02)
            self.assertTrue((self.remote / 'entered').exists(), 'first instance did not reach receive hook')
            second = self.cycle()
            self.assertNotEqual(second.returncode, 0)
            self.assertIn('already running', second.stderr)
            self.assertEqual(self.heads(), self.before)
        finally:
            (self.remote / 'release').touch()
            stdout, stderr = first.communicate(timeout=15)
        self.assert_success(subprocess.CompletedProcess([], first.returncode, stdout, stderr))

    def test_no_flock_in_path_fails_at_start(self):
        (self.bin / 'flock').unlink()
        result = self.cycle(env={**self.env, 'PATH': str(self.bin)})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('flock is required', result.stderr)
        self.assertFalse(self.state.exists())

    def test_leftover_database_journal_prevents_packing_and_push(self):
        (self.checkout / '.git/leave-journal').touch()
        result = self.cycle()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('no SQLite journal/WAL/SHM', result.stderr)
        self.assertNotIn('Pages prepared:', result.stdout)
        self.assertEqual(self.heads(), self.before)
        self.assertTrue((self.checkout / 'tg.db-journal').exists())

    # --- main moves on while the code stays pinned -------------------------------------

    def test_docs_merge_on_main_keeps_publishing_with_pinned_code(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        docs = self.docs_merge(main1)
        (self.checkout / '.git/extra-row').write_text('after-docs-merge')
        result = self.cycle()
        self.assert_success(result)
        self.assertIn('main advanced normally', result.stdout)
        main2, pages2 = self.heads()
        self.assertEqual(self.git('rev-parse', f'{main2}^'), docs)
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', docs, main2), 'tg.db')
        self.assertEqual(self.git('rev-parse', f'{pages2}^'), pages1)
        self.assertEqual(json.loads(self.git('show', f'{pages2}:build-info.json'))['source_commit'], self.code)
        self.assertEqual(self.checkpoint(), dict(zip(('refs/heads/main', 'refs/heads/gh-pages'), (main2, pages2))))
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.code)
        # Another docs merge with no database change: an empty data commit on it, Pages advances.
        docs2 = self.docs_merge(main2)
        self.assert_success(self.cycle())
        self.assertEqual(self.git('rev-parse', f'{self.heads()[0]}^'), docs2)
        self.assertEqual(self.git('rev-parse', f'{self.heads()[0]}^{{tree}}'), self.git('rev-parse', f'{docs2}^{{tree}}'))
        self.assertEqual(self.git('rev-parse', f'{self.heads()[1]}^'), pages2)

    def test_merge_after_ls_remote_without_db_change_skips_round_then_recovers(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        docs = self.docs_merge(main1, update=False)
        self.on_first('push', f"'{GIT}' --git-dir '{self.remote}' update-ref refs/heads/main {docs}")
        result = self.cycle()
        self.assert_skipped(result)
        self.assertIn('[rejected] (stale info)', result.stdout)
        self.assertEqual(self.heads(), (docs, pages1), 'gh-pages must not advance on a stale main')
        self.assertEqual(self.checkpoint(), dict(zip(('refs/heads/main', 'refs/heads/gh-pages'), (main1, pages1))))
        self.assert_success(self.cycle())
        self.assertEqual(self.git('rev-parse', f'{self.heads()[0]}^'), docs)
        self.assertEqual(self.git('rev-parse', f'{self.heads()[1]}^'), pages1)

    def test_lease_rejection_with_db_change_and_normal_merge_skips_round(self):
        docs = self.docs_merge(self.before[0], update=False)
        self.on_first('push', f"'{GIT}' --git-dir '{self.remote}' update-ref refs/heads/main {docs}")
        result = self.cycle()
        self.assert_skipped(result)
        self.assertIn('checkpoint unchanged', result.stderr)
        self.assertEqual(self.heads(), (docs, self.before[1]))
        # First round: the skip leaves the initial checkpoint (the refs it built on), not the candidates.
        self.assertEqual(self.checkpoint(), dict(zip(('refs/heads/main', 'refs/heads/gh-pages'), self.before)))
        self.assert_success(self.cycle())
        self.assertEqual(self.git('rev-parse', f'{self.heads()[0]}^'), docs)
        self.assertEqual(self.git('rev-parse', f'{self.heads()[1]}^'), self.before[1])

    def test_merge_during_collection_skips_without_push(self):
        docs = self.docs_merge(self.before[0], update=False)
        self.on_first('ls-remote', f"'{GIT}' --git-dir '{self.remote}' update-ref refs/heads/main {docs}")
        self.install_hook('pre-receive', 'touch push-attempt')
        self.assert_skipped(self.cycle())
        self.assertFalse((self.remote / 'push-attempt').exists())
        self.assertEqual(self.heads(), (docs, self.before[1]))
        self.assertEqual(self.checkpoint(), dict(zip(('refs/heads/main', 'refs/heads/gh-pages'), self.before)))

    def test_pages_rewound_to_ancestor_between_ls_remote_and_push_halts(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        # Without the explicit lease this would be a fast-forward and would clear HALT.
        self.on_first('push', f"'{GIT}' --git-dir '{self.remote}' update-ref refs/heads/gh-pages {self.before[1]}")
        self.assert_halted(self.cycle())
        self.assertEqual(self.heads(), (main1, self.before[1]))

    def test_pages_rewound_to_ancestor_before_round_halts(self):
        self.assert_success(self.cycle())
        main1, _ = self.heads()
        self.remote_git('update-ref', 'refs/heads/gh-pages', self.before[1])
        self.assert_halted(self.cycle())
        self.assertEqual(self.heads(), (main1, self.before[1]))

    def test_push_disconnect_with_concurrent_merge_keeps_halt(self):
        docs = self.docs_merge(self.before[0], update=False)
        self.on_first('push', f"'{GIT}' --git-dir '{self.remote}' update-ref refs/heads/main {docs}\n"
                              "    echo 'fatal: the remote end hung up unexpectedly' >&2\n    exit 128")
        self.assert_halted(self.cycle())
        self.assertEqual(self.heads(), (docs, self.before[1]))

    def test_main_history_rewrite_halts(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        rewritten = self.remote_git('commit-tree', f'{main1}^{{tree}}', '-p', f'{main1}^', '-m', 'Rewritten')
        self.remote_git('update-ref', 'refs/heads/main', rewritten)
        self.assert_halted(self.cycle())
        self.assertEqual(self.heads(), (rewritten, pages1))

    def test_someone_else_changing_tg_db_halts(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        other = self.remote_commit(main1, {'tg.db': ('100644', b'not our database')})
        self.assert_halted(self.cycle())
        self.assertEqual(self.heads(), (other, pages1))

    def test_tg_db_mode_only_change_halts(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        other = self.remote_commit(main1, {'tg.db': ('100755', self.git('rev-parse', f'{main1}:tg.db'))})
        self.assert_halted(self.cycle())
        self.assertEqual(self.heads(), (other, pages1))

    def test_first_start_refuses_when_main_lacks_code_sha(self):
        self.remote_git('update-ref', 'refs/heads/main', f'{self.code}^')
        heads = self.heads()
        database = (self.checkout / 'tg.db').read_bytes()
        result = self.cycle()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('remote main must contain --code-sha', result.stderr)
        self.assertFalse((self.state / 'refs.json').exists())
        self.assertFalse((self.state / 'HALT').exists())
        self.assertEqual(self.heads(), heads)
        self.assertEqual((self.checkout / 'tg.db').read_bytes(), database)

    # --- review round 2: boundary cases ------------------------------------------------
    #  1. no DB change still yields a main data commit; both refs in one atomic push
    #     (covered in test_two_cycles_in_plist_environment_with_pinned_code_and_exact_parent_trees)
    #  2. main's tg.db changed after the server advertised refs (inside the push) -> rejected, HALT kept
    #  3. gh-pages seen rewound at ls-remote, restored before the re-read -> HALT, never skip
    #  4. receipt shows gh-pages stale (even if restored before the re-read) -> HALT
    #  5. checkpoint SHAs well-formed but missing / not a commit -> HALT, file and DB preserved
    #  6. remote reachable but gh-pages (or main) missing -> HALT; remote unreachable -> exit 1, no HALT
    #  7. receipt truncated (no Done) / only one ref line / push timeout -> HALT

    def run_then(self, after, filter_output='cat'):
        """Shell for on_first: run the real command, then `after`, then replay its stdout through filter."""
        return (f"out=$('{GIT}' \"$@\") && code=0 || code=$?\n    {after}\n"
                f"    printf '%s\\n' \"$out\" | {filter_output}\n    exit $code")

    def test_tg_db_change_on_main_inside_push_is_rejected_and_halts(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        other = self.remote_commit(main1, {'tg.db': ('100644', b'not our database')}, update=False)
        # Runs after the server advertised main1, before its ref transaction: only a real main
        # update in the same atomic transaction notices it. This round has no DB change.
        self.install_hook('pre-receive', f'cat >/dev/null\nenv -u GIT_QUARANTINE_PATH git update-ref refs/heads/main {other}')
        result = self.cycle()
        self.assertIn('[remote rejected] (atomic transaction failed)', result.stdout)
        self.assert_halted(result)
        self.assertEqual(self.heads(), (other, pages1), 'old-database pages must not be published')
        self.assertEqual(self.checkpoint(), dict(zip(('refs/heads/main', 'refs/heads/gh-pages'), (main1, pages1))))

    def test_pages_rewound_at_ls_remote_then_restored_halts(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        docs = self.docs_merge(main1, update=False)
        rgit = f"'{GIT}' --git-dir '{self.remote}' update-ref"
        self.on_first('ls-remote', f"{rgit} refs/heads/main {docs}; {rgit} refs/heads/gh-pages {self.before[1]}\n    "
                      + self.run_then(f'{rgit} refs/heads/gh-pages {pages1}'))
        self.install_hook('pre-receive', 'touch push-attempt')
        self.assert_halted(self.cycle())
        self.assertFalse((self.remote / 'push-attempt').exists())
        self.assertEqual(self.heads(), (docs, pages1))

    def test_receipt_with_pages_stale_halts_even_if_restored(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        docs = self.docs_merge(main1, update=False)
        rgit = f"'{GIT}' --git-dir '{self.remote}' update-ref"
        self.on_first('push', f"{rgit} refs/heads/main {docs}; {rgit} refs/heads/gh-pages {self.before[1]}\n    "
                      + self.run_then(f'{rgit} refs/heads/gh-pages {pages1}'))
        result = self.cycle()
        self.assertIn('refs/heads/gh-pages\t[rejected] (stale info)', result.stdout)
        self.assert_halted(result)
        self.assertEqual(self.heads(), (docs, pages1))

    def test_checkpoint_with_missing_or_non_commit_sha_halts(self):
        for value in ('0' * 40, None):
            with self.subTest(value=value):
                self.setUp()
                self.assert_success(self.cycle())
                main1, pages1 = self.heads()
                if value is None:
                    value = self.git('rev-parse', f'{main1}^{{tree}}')  # exists, but is a tree
                text = json.dumps({'refs/heads/main': value, 'refs/heads/gh-pages': pages1}) + '\n'
                (self.state / 'refs.json').write_text(text)
                database = (self.checkout / 'tg.db').read_bytes()
                result = self.cycle()
                self.assertIn('is unreadable (not a usable local commit', result.stderr)
                self.assert_halted(result)
                self.assertEqual((self.state / 'refs.json').read_text(), text)
                self.assertEqual((self.checkout / 'tg.db').read_bytes(), database)
                self.assertEqual(self.heads(), (main1, pages1))

    def test_missing_remote_branch_halts(self):
        for branch in ('gh-pages', 'main'):
            with self.subTest(branch=branch):
                self.setUp()
                self.assert_success(self.cycle())
                self.remote_git('update-ref', '-d', f'refs/heads/{branch}')
                heads = self.git('--git-dir', str(self.remote), 'for-each-ref')
                result = self.cycle()
                self.assertIn('lacks', result.stderr)
                self.assert_halted(result)
                self.assertEqual(self.git('--git-dir', str(self.remote), 'for-each-ref'), heads)

    def test_unreachable_remote_fails_without_halt(self):
        self.assert_success(self.cycle())
        self.git('remote', 'set-url', 'origin', (self.root / 'gone.git').as_uri())
        result = self.cycle()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse((self.state / 'HALT').exists())
        self.git('remote', 'set-url', 'origin', self.remote.as_uri())
        self.assert_success(self.cycle())

    def test_unclear_push_receipt_keeps_halt(self):
        for name, flt in (('truncated', "grep -v '^Done$'"), ('one ref', 'grep -v gh-pages')):
            with self.subTest(name):
                self.setUp()
                rgit = f"'{GIT}' --git-dir '{self.remote}' update-ref"
                docs = self.docs_merge(self.before[0], update=False)
                self.on_first('push', f'{rgit} refs/heads/main {docs}\n    ' + self.run_then(':', flt))
                result = self.cycle()
                self.assertIn('[rejected] (stale info)', result.stdout)
                self.assert_halted(result)
                self.assertEqual(self.heads(), (docs, self.before[1]))

    # --- review round 3: a failed initial fetch, and receipts with stray lines ----------
    #  8. fetch reports gh-pages missing, branch restored before any re-check -> HALT
    #  9. fetch reports a missing ref, then the remote disconnects -> HALT (no network excuse)
    # 10. fetch fails like a network error, ls-remote then shows gh-pages rewound -> HALT
    # 11. fetch fails like a network error, ls-remote shows nothing odd -> HALT (cause unknown)
    # 12. fetch and ls-remote both fail on the network -> exit 1, no HALT, then publishes normally
    #     (test_unreachable_remote_fails_without_halt)
    # 13. receipt matches but carries one extra, incomplete status line -> HALT

    NETWORK_ERROR = "echo 'fatal: unable to access remote: Could not resolve host' >&2\n    exit 128"

    def test_fetch_reports_missing_pages_then_restored_halts(self):
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        rgit = f"'{GIT}' --git-dir '{self.remote}' update-ref"
        self.on_first('fetch', f'{rgit} -d refs/heads/gh-pages\n    '
                      + self.run_then(f'{rgit} refs/heads/gh-pages {pages1}'))
        result = self.cycle()
        self.assertIn("couldn't find remote ref", result.stderr)
        self.assertIn('lacks', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), (main1, pages1))

    def test_fetch_reports_missing_ref_then_remote_disconnects_halts(self):
        self.assert_success(self.cycle())
        gone = self.root / 'gone.git'
        self.on_first('fetch', f"'{GIT}' --git-dir '{self.remote}' update-ref -d refs/heads/gh-pages\n    "
                      + self.run_then(f"mv '{self.remote}' '{gone}'"))
        result = self.cycle()
        self.assertIn("couldn't find remote ref", result.stderr)
        self.assert_halted(result)
        self.assertFalse(self.remote.exists())

    def test_fetch_failure_then_pages_rewound_at_ls_remote_halts(self):
        self.assert_success(self.cycle())
        main1, _ = self.heads()
        self.on_first('fetch', f"'{GIT}' --git-dir '{self.remote}' update-ref refs/heads/gh-pages {self.before[1]}\n"
                               f'    {self.NETWORK_ERROR}')
        result = self.cycle()
        self.assertIn('differs from the checkpoint', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), (main1, self.before[1]))

    def test_fetch_failure_with_reachable_consistent_remote_halts(self):
        self.assert_success(self.cycle())
        heads = self.heads()
        self.on_first('fetch', self.NETWORK_ERROR)
        result = self.cycle()
        self.assertIn('cause unknown', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), heads)

    def test_receipt_with_extra_incomplete_status_line_halts(self):
        rgit = f"'{GIT}' --git-dir '{self.remote}' update-ref"
        docs = self.docs_merge(self.before[0], update=False)
        extra = "awk 'NR==1{print; print \"!\\trefs/heads/main\"; next} {print}'"
        self.on_first('push', f'{rgit} refs/heads/main {docs}\n    ' + self.run_then(':', extra))
        result = self.cycle()
        self.assertIn('[rejected] (stale info)', result.stdout)
        self.assertIn('!\trefs/heads/main\n', result.stdout)
        self.assert_halted(result)
        self.assertEqual(self.heads(), (docs, self.before[1]))

    def test_push_timeout_keeps_halt(self):
        self.on_first('push', 'exec sleep 30')
        driver = ("import sys; sys.path.insert(0, 'tools'); import mac_publish; mac_publish.PUSH_TIMEOUT = 2; "
                  f"sys.argv = ['mac_publish.py', '--code-sha', '{self.code}']; sys.exit(mac_publish.main())")
        result = subprocess.run([sys.executable, '-c', driver], cwd=self.checkout, env=self.env,
                                timeout=60, capture_output=True, text=True)
        self.assertIn('timed out', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), self.before)

    def test_corrupt_checkpoint_halts_and_preserves_state(self):
        self.assert_success(self.cycle())
        heads = self.heads()
        (self.state / 'refs.json').write_text('{"refs/heads/main": ')
        database = (self.checkout / 'tg.db').read_bytes()
        self.assert_halted(self.cycle())
        self.assertEqual((self.state / 'refs.json').read_text(), '{"refs/heads/main": ')
        self.assertEqual((self.checkout / 'tg.db').read_bytes(), database)
        self.assertEqual(self.heads(), heads)


def _load_mac_publish():
    spec = importlib.util.spec_from_file_location('mac_publish_search_test', ROOT / 'tools/mac_publish.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SearchBaselineFetchTests(unittest.TestCase):
    def setUp(self):
        self.mac_publish = _load_mac_publish()
        temporary = tempfile.TemporaryDirectory(prefix='search-baseline-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.env = {'PATH': f'{self.bin}:{os.environ["PATH"]}'}
        self.baseline = self.root / 'verified-search-baseline.json'
        self.calls = self.root / 'calls.jsonl'

    def install_fake_curl(self, *, body=b'', status=200, exits=(0,), gzip_bomb_bytes=0):
        self.calls.unlink(missing_ok=True)
        bomb_file = self.root / 'bomb.gz'
        written_file = self.root / 'written.txt'
        written_file.unlink(missing_ok=True)
        if gzip_bomb_bytes:
            bomb_file.write_bytes(gzip.compress(b'A' * gzip_bomb_bytes))
        body_file = self.root / 'body.bin'
        body_file.write_bytes(body)
        curl = self.bin / 'curl'
        curl.write_text(f'''#!{sys.executable}
import gzip, json, os, pathlib, sys
args = sys.argv[1:]
log = pathlib.Path({str(self.calls)!r})
attempt = len(log.read_text().splitlines()) if log.exists() else 0
with log.open('a') as stream:
    stream.write(json.dumps(args) + '\\n')
if {gzip_bomb_bytes!r}:
    total = 0
    written = pathlib.Path({str(written_file)!r})
    written_tmp = written.with_name(f'.{{written.name}}.{{os.getpid()}}.tmp')
    def record_written(value):
        written_tmp.write_text(str(value), encoding='ascii')
        os.replace(written_tmp, written)
    try:
        with gzip.open({str(bomb_file)!r}, 'rb') as gz:
            while chunk := gz.read(65536):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                total += len(chunk)
                record_written(total)
        sys.stdout.buffer.write(b'200')
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        record_written(total)
        sys.exit(0)
    sys.exit(0)
exits = {list(exits)!r}
code = exits[attempt] if attempt < len(exits) else exits[-1]
if code == 0:
    sys.stdout.buffer.write(pathlib.Path({str(body_file)!r}).read_bytes())
    sys.stdout.buffer.write(str({status}).encode('ascii'))
    sys.stdout.buffer.flush()
sys.exit(code)
''')
        curl.chmod(0o755)
        return written_file

    def read_calls(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_transient_codes_retry_with_3s_delay_and_succeed(self):
        expected = b'{"items":[{"id":"ok"}]}\n'
        for code in (28, 35, 52, 56):
            with self.subTest(code=code):
                self.baseline.unlink(missing_ok=True)
                self.install_fake_curl(body=expected, exits=(code, 0))
                sleeps = []
                self.mac_publish.fetch_verified_search_baseline(
                    expected, self.baseline, env=self.env, sleep=sleeps.append,
                )
                self.assertEqual(self.baseline.read_bytes(), expected)
                self.assertEqual(sleeps, [3])
                calls = self.read_calls()
                self.assertEqual(len(calls), 2)
                self.assertIn('--compressed', calls[0])
                self.assertNotIn('--max-filesize', calls[0])
                self.assertEqual(calls[0][calls[0].index('--connect-timeout') + 1], '15')
                self.assertEqual(calls[0][calls[0].index('--max-time') + 1], '60')

        self.baseline.unlink(missing_ok=True)
        self.install_fake_curl(body=expected, exits=(28, 56, 0))
        sleeps = []
        self.mac_publish.fetch_verified_search_baseline(
            expected, self.baseline, env=self.env, sleep=sleeps.append,
        )
        self.assertEqual(self.baseline.read_bytes(), expected)
        self.assertEqual(sleeps, [3, 3])
        self.assertEqual(len(self.read_calls()), 3)

    def test_three_transient_failures_stop_without_extra_retry(self):
        expected = b'{"items":[]}\n'
        self.install_fake_curl(body=expected, exits=(28, 28, 28, 0))
        sleeps = []
        with self.assertRaisesRegex(RuntimeError, 'curl exited 28'):
            self.mac_publish.fetch_verified_search_baseline(
                expected, self.baseline, env=self.env, sleep=sleeps.append,
            )
        self.assertEqual(len(self.read_calls()), 3)
        self.assertEqual(sleeps, [3, 3])
        self.assertFalse(self.baseline.exists())

    def test_non_transient_codes_never_retry(self):
        expected = b'{"items":[]}\n'
        for code in (6, 7, 22, 61):
            with self.subTest(code=code):
                self.baseline.unlink(missing_ok=True)
                self.install_fake_curl(body=expected, exits=(code, 0))
                sleeps = []
                with self.assertRaisesRegex(RuntimeError, f'curl exited {code}'):
                    self.mac_publish.fetch_verified_search_baseline(
                        expected, self.baseline, env=self.env, sleep=sleeps.append,
                    )
                self.assertEqual(len(self.read_calls()), 1)
                self.assertEqual(sleeps, [])
                self.assertFalse(self.baseline.exists())

    def test_gzip_bomb_killed_at_streaming_cap_without_retry(self):
        expected = b'{"items":[{"id":"1"}]}\n'
        bomb_size = 8 * 1024 * 1024
        written_file = self.install_fake_curl(gzip_bomb_bytes=bomb_size)
        sleeps = []
        with self.assertRaisesRegex(RuntimeError, 'exceeds expected size'):
            self.mac_publish.fetch_verified_search_baseline(
                expected, self.baseline, env=self.env, sleep=sleeps.append,
            )
        self.assertEqual(len(self.read_calls()), 1)
        self.assertEqual(sleeps, [])
        self.assertFalse(self.baseline.exists())
        written = int(written_file.read_text()) if written_file.exists() else 0
        self.assertLess(written, bomb_size // 4)

    def test_exact_byte_comparison_rejects_shorter_longer_flipped_and_non_200(self):
        expected = b'{"items":[{"id":"1"}]}\n'
        cases = (
            ('shorter', expected[:-1], 200, 'differs from the Pages parent'),
            ('longer', expected + b' ', 200, 'exceeds expected size'),
            ('flipped', b'{"items":[{"id":"2"}]}\n', 200, 'differs from the Pages parent'),
            ('non-200', expected, 206, 'returned HTTP 206'),
        )
        for label, body, status, pattern in cases:
            with self.subTest(case=label):
                self.baseline.unlink(missing_ok=True)
                self.install_fake_curl(body=body, status=status)
                sleeps = []
                with self.assertRaisesRegex(RuntimeError, pattern):
                    self.mac_publish.fetch_verified_search_baseline(
                        expected, self.baseline, env=self.env, sleep=sleeps.append,
                    )
                self.assertEqual(len(self.read_calls()), 1)
                self.assertEqual(sleeps, [])
                self.assertFalse(self.baseline.exists())
