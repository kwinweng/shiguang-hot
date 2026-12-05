"""Run the public pipeline under a checkout-wide lock, or in an isolated copy."""
import argparse
import fcntl
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from contextlib import closing, redirect_stdout, redirect_stderr


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError('limit must be positive')
    return number


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--log-dir', type=Path, default=None)
    parser.add_argument('--dry-run', action='store_true', help='validate and print plan; no scrape or git')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--no-publish', action='store_true',
                      help='collect, persist and build the legacy site without pushing Pages')
    mode.add_argument('--test-dir', type=Path, help='new directory for isolated database, media and site; never git')
    parser.add_argument('--limit', type=positive,
                        help='sample up to N public sources, first page only, no media; '
                             'at most N logical HTTP attempts; requires --test-dir')
    args = parser.parse_args(argv)
    if args.limit and not args.test_dir:
        parser.error('--limit requires --test-dir')
    args.checkout = args.checkout.resolve()
    if args.test_dir:
        args.test_dir = args.test_dir.resolve()
        if args.test_dir.exists() or args.test_dir.is_relative_to(args.checkout) or args.checkout.is_relative_to(args.test_dir):
            parser.error('--test-dir must be a new directory outside the checkout')
    if not (args.checkout / 'pipeline.py').is_file() or not (args.checkout / 'tg.db').is_file():
        parser.error('checkout requires pipeline.py and a known tg.db')
    return args


def isolated_copy(checkout, target):
    target.mkdir(parents=True)
    # Explicit allowlist: never copy .env, credentials, private inputs or Git metadata.
    for name in ('pipeline.py', 'sources.json', 'trial-sources.json', 'shiguang', 'web', 'public-feeds'):
        source = checkout / name
        if source.is_dir():
            shutil.copytree(source, target / name, ignore=shutil.ignore_patterns('__pycache__'))
        elif source.is_file():
            shutil.copy2(source, target / name)
    with closing(sqlite3.connect(f'file:{checkout / "tg.db"}?mode=ro', uri=True)) as source:
        with closing(sqlite3.connect(target / 'tg.db')) as destination:
            source.backup(destination)


def run_pipeline(root, limit=None):
    # A fresh interpreter ensures all module ROOT constants point at the isolated copy.
    program = '''
import runpy, sys
sys.path.insert(0, sys.argv[1])
if sys.argv[2]:
    from shiguang.ingest import scheduler, trial
    limit = int(sys.argv[2])
    original_run = scheduler.run
    def run(db, sources, **kwargs):
        sources = [source for _, source in scheduler.plans(
            [s for s in sources if s.get('visibility') == 'public'])][:limit]
        return original_run(db, sources, first_page_only=True, **kwargs)
    scheduler.run = run
    trial.run = lambda *args, **kwargs: None
runpy.run_path(sys.argv[1] + '/pipeline.py', run_name='__main__')
'''
    env = os.environ.copy()
    for name in ('SOURCES_OVERRIDE', 'SITE_OUT'):
        env.pop(name, None)
    env.update(TZ='Asia/Shanghai', SITE_MODE='public', MAIL_DIGEST='0', NO_FETCH='0', PYTHONUNBUFFERED='1')
    subprocess.run([sys.executable, '-c', program, str(root), str(limit or '')], cwd=root, env=env, check=True)


def execute(args):
    root = args.checkout
    if args.test_dir:
        isolated_copy(root, args.test_dir)
        run_pipeline(args.test_dir, args.limit)
        return
    def git(*values):
        return subprocess.check_output(['git', *values], cwd=root, text=True).strip()
    if git('branch', '--show-current') != 'main':
        raise RuntimeError('normal mode requires main')
    def require_legacy_database(ref):
        if not git('ls-tree', ref, '--', 'tg.db').startswith('100644 blob '):
            raise RuntimeError(f'legacy database sync disabled: {ref} does not track a regular tg.db')

    require_legacy_database('HEAD')
    if git('--no-optional-locks', 'status', '--porcelain', '--untracked-files=normal'):
        raise RuntimeError('normal mode requires a clean worktree; preserve and resolve pending data first')
    subprocess.run(['git', 'fetch', 'origin', 'main'], cwd=root, check=True)
    require_legacy_database('origin/main')
    local_commits = git('rev-list', 'origin/main..HEAD')
    if local_commits:
        if git('rev-list', '--merges', 'origin/main..HEAD'):
            raise RuntimeError('unpushed history contains a merge; refusing reset; preserve and resolve manually')
        paths = set(git('diff', '--name-only', '-z', 'origin/main...HEAD').split('\0')) - {''}
        if paths != {'tg.db'}:
            raise RuntimeError('unpushed commits change files outside tg.db; refusing reset; preserve and resolve manually')
        sha = git('rev-parse', 'HEAD')
        backup = f'backup/{sha}'
        # An existing backup is acceptable only if it preserves this exact commit.
        if git('branch', '--list', backup):
            if git('rev-parse', backup) != sha:
                raise RuntimeError(f'{backup} already exists at another commit; refusing reset')
        else:
            subprocess.run(['git', 'branch', backup, sha], cwd=root, check=True)
        print(f'Preserved unpushed database commits in {backup}; resetting to origin/main', flush=True)
        subprocess.run(['git', 'reset', '--hard', 'origin/main'], cwd=root, check=True)
    else:
        subprocess.run(['git', 'merge', '--ff-only', 'origin/main'], cwd=root, check=True)
    run_pipeline(root)
    subprocess.run(['sh', 'tools/persist_action_data.sh'], cwd=root, check=True)
    subprocess.run([sys.executable, 'tools/write_build_info.py'], cwd=root, check=True)


def main(argv=None):
    args = arguments(argv)
    allowed = args.no_publish or args.test_dir is not None
    refusal = 'Box publish mode disabled: use the verified Mini publisher, or pass --no-publish or --test-dir'
    if args.dry_run:
        print(f'checkout={args.checkout} output={args.test_dir or args.checkout} limit={args.limit} '
              f'push={args.no_publish} pages=False; dry-run: no execution')
        if not allowed:
            print(refusal)
        return 0
    if not allowed:
        print(refusal, file=sys.stderr)
        return 2
    logs = (args.log_dir or args.checkout / 'logs/box-scrape').resolve()
    logs.mkdir(parents=True, exist_ok=True)
    os.environ['TZ'] = 'Asia/Shanghai'
    import time
    time.tzset()
    with open(args.checkout / '.box-scrape.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('box scrape busy; skipped')
            return 1 if args.no_publish else 0
        logfile = logs / (datetime.now().strftime('%Y-%m-%dT%H%M%S') + f'-{os.getpid()}.log')
        print(f'log={logfile}', flush=True)
        with logfile.open('a', buffering=1) as output, redirect_stdout(output), redirect_stderr(output):
            # Child processes inherit file descriptors, not Python stream redirects.
            saved = os.dup(1), os.dup(2)
            try:
                os.dup2(output.fileno(), 1)
                os.dup2(output.fileno(), 2)
                print(f'start {datetime.now().isoformat()}', flush=True)
                execute(args)
                print(f'success {datetime.now().isoformat()}', flush=True)
            except Exception as error:
                print(f'failed: {type(error).__name__}: {error}', flush=True)
                return 1
            finally:
                os.dup2(saved[0], 1)
                os.dup2(saved[1], 2)
                for descriptor in saved:
                    os.close(descriptor)
    return 0


if __name__ == '__main__':
    sys.exit(main())
