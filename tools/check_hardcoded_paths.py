#!/usr/bin/env python3
"""Static gate blocking hardcoded Homebrew Python and personal /Users/<user>/ paths.

Pure standard-library Python. Intended for both CLI invocation and unit-test import.
Never opens or reads tg.db or follows symlinks.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCAN_DIRS = ('rebang', 'tools', 'tests', 'scripts')
SKIP_DIR_NAMES = frozenset({
    '__pycache__',
    '.git',
    '.pytest_cache',
    '.ruff_cache',
    'node_modules',
})
BINARY_SUFFIXES = frozenset({
    '.pyc', '.pyo', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico',
    '.woff', '.woff2', '.ttf', '.otf', '.pdf', '.zip', '.gz', '.tar',
    '.bz2', '.xz', '.db', '.sqlite', '.sqlite3',
})
FORBIDDEN_FILENAMES = frozenset({'tg.db'})

# Patterns are assembled without embedding literal violations in this source file.
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        'hardcoded-homebrew-python',
        re.compile(r'/opt/homebrew/bin/' r'python3(?:\.\d+)?\b'),
    ),
    (
        'hardcoded-users-path',
        re.compile(r'/Users/[A-Za-z0-9._-]+(?:\\?[ \t]+[A-Za-z0-9._-]+)*/'),
    ),
)

# Minimal audited baseline for pre-existing synthetic redaction fixtures in the repo.
# Only the exact matched prefix is exempted; any other path in the same file still fails.
ALLOWED_BASELINE: dict[str, frozenset[str]] = {
    'tests/test_rebang_health.py': frozenset({'/Users/' 'private/'}),
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    match: str
    snippet: str

    def format(self) -> str:
        return f'{self.path}:{self.line}: [{self.rule}] {self.match}'


def _is_binary_file(path: Path) -> bool:
    if path.suffix.lower() in BINARY_SUFFIXES:
        return True
    try:
        with path.open('rb') as handle:
            chunk = handle.read(4096)
    except OSError:
        return True
    return b'\x00' in chunk


def scan_text(
    text: str,
    rel_path: str,
    *,
    allowed_baseline: dict[str, frozenset[str]] | None = None,
) -> list[Finding]:
    baseline = ALLOWED_BASELINE if allowed_baseline is None else allowed_baseline
    allowed_tokens = baseline.get(rel_path, frozenset())
    findings: list[Finding] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in RULES:
            for match in pattern.finditer(line):
                token = match.group(0)
                if token in allowed_tokens:
                    continue
                findings.append(
                    Finding(
                        path=rel_path,
                        line=line_no,
                        rule=rule_name,
                        match=token,
                        snippet=line.strip(),
                    )
                )
    return findings


def iter_scan_files(
    root: Path = ROOT,
    *,
    scan_dirs: tuple[str, ...] = DEFAULT_SCAN_DIRS,
) -> list[Path]:
    resolved_root = root.resolve()
    files: list[Path] = []
    for rel_dir in scan_dirs:
        base = root / rel_dir
        if not base.exists() or base.is_symlink() or not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in SKIP_DIR_NAMES and not os.path.islink(os.path.join(dirpath, d))
            )
            for name in sorted(filenames):
                if name in FORBIDDEN_FILENAMES:
                    continue
                full = Path(dirpath) / name
                try:
                    st = full.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                try:
                    full.resolve().relative_to(resolved_root)
                except ValueError:
                    continue
                if _is_binary_file(full):
                    continue
                files.append(full)
    return files


def scan_root(
    root: Path = ROOT,
    *,
    scan_dirs: tuple[str, ...] = DEFAULT_SCAN_DIRS,
    allowed_baseline: dict[str, frozenset[str]] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    for path in iter_scan_files(root, scan_dirs=scan_dirs):
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except OSError:
            continue
        findings.extend(scan_text(text, rel, allowed_baseline=allowed_baseline))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Check rebang/, tools/, tests/, scripts/ for hardcoded local paths.'
    )
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument(
        '--dirs',
        nargs='+',
        default=list(DEFAULT_SCAN_DIRS),
        help='Relative directories under --root to scan.',
    )
    args = parser.parse_args(argv)
    scan_dirs = tuple(args.dirs)
    files = iter_scan_files(args.root, scan_dirs=scan_dirs)
    findings: list[Finding] = []
    for path in files:
        rel = path.relative_to(args.root).as_posix()
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except OSError:
            continue
        findings.extend(scan_text(text, rel))

    if findings:
        for finding in findings:
            print(f'FAIL: {finding.format()}', file=sys.stderr)
        print(
            f'hardcoded paths check failed: {len(findings)} violation(s) across {len(files)} file(s)',
            file=sys.stderr,
        )
        return 1
    print(f'hardcoded paths ok ({len(files)} files scanned)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
