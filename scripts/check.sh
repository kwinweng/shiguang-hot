#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/check.sh [--help]

Run offline verification checks for shiguang-hot without network access or secrets:
  1. uv run --offline --python 3.11 --with-requirements requirements-test.txt python tools/lint_repo_rules.py
  2. uv run --offline --python 3.11 --with-requirements requirements-test.txt python -m ruff check --no-cache --select F401,F841,F811 rebang tools tests
  3. uv run --offline --python 3.11 --with-requirements requirements-test.txt python -m pytest -q -rs
  4. node --test tests/*.test.js

Also verifies git status and git diff before and after execution to ensure no tracked files are modified.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Error: unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

if command -v getconf >/dev/null 2>&1; then
  DARWIN_TMP="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || true)"
  if [[ -n "${DARWIN_TMP}" && -d "${DARWIN_TMP}" ]]; then
    export TMPDIR="${DARWIN_TMP}"
  fi
fi

for cmd in git uv node; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    printf 'Error: required command not found: %s\n' "${cmd}" >&2
    exit 1
  fi
done

BEFORE_STATUS="$(git status --porcelain)"
BEFORE_DIFF="$(git diff)"

TOTAL_START="${SECONDS}"

run_step() {
  local label="$1"
  shift
  local start="${SECONDS}"
  printf '==> [%s] starting...\n' "${label}"
  if "$@"; then
    local elapsed=$((SECONDS - start))
    printf '==> [%s] PASS (%ss)\n\n' "${label}" "${elapsed}"
  else
    local rc=$?
    local elapsed=$((SECONDS - start))
    printf '==> [%s] FAIL (exit=%s, %ss)\n' "${label}" "${rc}" "${elapsed}" >&2
    exit "${rc}"
  fi
}

resolve_playwright_pin() {
  local uv_cache_dir
  uv_cache_dir="$(uv cache dir)"
  uv run --offline --python 3.11 --with-requirements requirements-test.txt python - "${uv_cache_dir}" <<'PY'
import importlib.metadata
import json
import os
import pathlib
import platform
import re
import sys

import playwright

uv_cache = pathlib.Path(sys.argv[1])
browsers_env = os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '').strip()
if browsers_env and browsers_env != '0':
    browsers_dir = pathlib.Path(browsers_env)
elif platform.system() == 'Darwin':
    browsers_dir = pathlib.Path.home() / 'Library/Caches/ms-playwright'
else:
    xdg_cache = os.environ.get('XDG_CACHE_HOME', '').strip()
    browsers_dir = (pathlib.Path(xdg_cache) if xdg_cache else pathlib.Path.home() / '.cache') / 'ms-playwright'


def headless_rev(pkg_dir: pathlib.Path) -> str | None:
    manifest = pkg_dir / 'driver/package/browsers.json'
    if not manifest.is_file():
        return None
    data = json.loads(manifest.read_text(encoding='utf-8'))
    for entry in data.get('browsers', []):
        if entry.get('name') == 'chromium-headless-shell':
            return str(entry.get('revision', ''))
    return None


def has_browser(rev: str | None) -> bool:
    if not rev:
        return False
    return (browsers_dir / f'chromium_headless_shell-{rev}').is_dir()


default_ver = importlib.metadata.version('playwright')
default_rev = headless_rev(pathlib.Path(playwright.__file__).parent)
if has_browser(default_rev):
    sys.exit(0)

candidates: list[tuple[tuple[int, ...], str, str]] = []
archive_root = uv_cache / 'archive-v0'
if archive_root.is_dir():
    for dist_info in archive_root.glob('*/playwright-*.dist-info'):
        m = re.fullmatch(r'playwright-(\d+(?:\.\d+)*)\.dist-info', dist_info.name)
        if not m:
            continue
        ver = m.group(1)
        rev = headless_rev(dist_info.parent / 'playwright')
        if has_browser(rev):
            key = tuple(int(part) for part in ver.split('.'))
            candidates.append((key, ver, rev or ''))

if candidates:
    candidates.sort(reverse=True)
    _, ver, rev = candidates[0]
    print(
        f'==> [info] cached playwright=={default_ver} expects missing chromium_headless_shell-{default_rev}; '
        f'using cached playwright=={ver} matching local chromium_headless_shell-{rev}',
        file=sys.stderr,
    )
    print(f'playwright=={ver}')
    sys.exit(0)

print(
    f'Error: offline Playwright browser mismatch: cached playwright=={default_ver} expects '
    f'{browsers_dir}/chromium_headless_shell-{default_rev}, and no cached playwright version '
    f'in {archive_root} matches local browsers in {browsers_dir}.',
    file=sys.stderr,
)
sys.exit(1)
PY
}

run_step "1/4 lint_repo_rules" \
  uv run --offline --python 3.11 --with-requirements requirements-test.txt python tools/lint_repo_rules.py

run_step "2/4 ruff_deadcode" \
  uv run --offline --python 3.11 --with-requirements requirements-test.txt python -m ruff check --no-cache --select F401,F841,F811 rebang tools tests

PW_PIN="$(resolve_playwright_pin)"
PYTEST_CMD=(uv run --offline --python 3.11 --with-requirements requirements-test.txt)
if [[ -n "${PW_PIN}" ]]; then
  PYTEST_CMD+=(--with "${PW_PIN}")
fi
PYTEST_CMD+=(python -m pytest -q -rs)

run_step "3/4 pytest" "${PYTEST_CMD[@]}"

shopt -s nullglob
JS_TESTS=(tests/*.test.js)
shopt -u nullglob
if [[ ${#JS_TESTS[@]} -eq 0 ]]; then
  printf 'Error: no test files matched tests/*.test.js\n' >&2
  exit 1
fi

run_step "4/4 node-test" \
  node --test "${JS_TESTS[@]}"

AFTER_STATUS="$(git status --porcelain)"
AFTER_DIFF="$(git diff)"

if [[ "${AFTER_STATUS}" != "${BEFORE_STATUS}" || "${AFTER_DIFF}" != "${BEFORE_DIFF}" ]]; then
  printf 'Error: working tree changed during offline checks (tracked files or untracked artifacts modified).\n' >&2
  printf '--- git status --porcelain ---\n%s\n' "${AFTER_STATUS}" >&2
  exit 1
fi

TOTAL_ELAPSED=$((SECONDS - TOTAL_START))
printf '==> All offline checks PASSED (total %ss, working tree unchanged)\n' "${TOTAL_ELAPSED}"
