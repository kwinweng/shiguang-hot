#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/verify.sh [--full] [--help]

Single-entry offline self-verification gate for shiguang-hot (default fast mode <=90s):
  Step 1: Runtime (PATH python3/node) & tg.db redline cleanliness check
  Step 2: Hardcoded path static gate (python3 tools/check_hardcoded_paths.py)
  Step 3: Static & offline tests (lint_repo_rules, ruff, node --test, core/changed pytest)
          Pass --full to run the complete offline pytest suite including browser tests.
  Step 4: Isolated /tmp offline contract & static template smoke check (trap cleanup)
EOF
}

MODE="fast"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --full)
      MODE="full"
      shift
      ;;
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

TOTAL_START="${SECONDS}"
SMOKE_DIR=""

cleanup() {
  if [[ -n "${SMOKE_DIR}" && -d "${SMOKE_DIR}" ]]; then
    rm -rf "${SMOKE_DIR}"
  fi
}
trap cleanup EXIT INT TERM

STEP1_STATUS="PENDING"
STEP2_STATUS="PENDING"
STEP3A_STATUS="PENDING"
STEP3B_STATUS="PENDING"
STEP3C_STATUS="PENDING"
STEP3D_STATUS="PENDING"
STEP3E_STATUS="SKIPPED (fast mode; pass --full for full suite)"
STEP4_STATUS="PENDING"
TREE_STATUS="UNKNOWN"
OVERALL_STATUS="FAIL"

HEAD_SHA="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
HEAD_SHORT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
BRANCH_NAME="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"

print_summary() {
  local total_elapsed=$((SECONDS - TOTAL_START))
  printf '\n=== VERIFY SUMMARY ===\n'
  printf 'mode: %s\n' "${MODE}"
  printf 'branch: %s\n' "${BRANCH_NAME}"
  printf 'head_sha: %s (%s)\n' "${HEAD_SHA}" "${HEAD_SHORT}"
  printf 'working_tree: %s\n' "${TREE_STATUS}"
  printf 'step1_runtime_and_redline: %s\n' "${STEP1_STATUS}"
  printf 'step2_hardcoded_paths: %s\n' "${STEP2_STATUS}"
  printf 'step3a_lint_repo_rules: %s\n' "${STEP3A_STATUS}"
  printf 'step3b_ruff_deadcode: %s\n' "${STEP3B_STATUS}"
  printf 'step3c_node_test: %s\n' "${STEP3C_STATUS}"
  printf 'step3d_pytest_core_or_full: %s\n' "${STEP3D_STATUS}"
  printf 'step3e_pytest_browser_suite: %s\n' "${STEP3E_STATUS}"
  printf 'step4_contract_smoke: %s\n' "${STEP4_STATUS}"
  printf 'overall: %s\n' "${OVERALL_STATUS}"
  printf 'total_duration: %ss\n' "${total_elapsed}"
  printf '======================\n'
}

fail_and_exit() {
  local rc="$1"
  OVERALL_STATUS="FAIL"
  print_summary
  exit "${rc}"
}

# Step 1: Runtime (current PATH python3/node) and tg.db redline cleanliness
STEP_START="${SECONDS}"
printf '==> [Step 1] runtime & tg.db redline check...\n'
for cmd in git python3 node; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    printf 'Error: required command not found in PATH: %s\n' "${cmd}" >&2
    STEP1_STATUS="FAIL ($((SECONDS - STEP_START))s)"
    fail_and_exit 1
  fi
done

printf '    python3: ok (%s)\n' "$(python3 --version 2>&1)"
printf '    node: ok (%s)\n' "$(node --version 2>&1)"

TG_STATUS="$(git status --porcelain -- tg.db tg.db-journal tg.db-wal tg.db-shm 2>/dev/null || true)"
TG_CACHED="$(git diff --cached --name-only -- tg.db tg.db-journal tg.db-wal tg.db-shm 2>/dev/null || true)"
if [[ -n "${TG_STATUS}" || -n "${TG_CACHED}" ]]; then
  printf 'Error: tg.db redline violated — tg.db must not be modified, staged, or untracked.\n' >&2
  printf '%s\n' "${TG_STATUS}" >&2
  STEP1_STATUS="FAIL ($((SECONDS - STEP_START))s)"
  fail_and_exit 1
fi

BEFORE_STATUS="$(git status --porcelain)"
BEFORE_DIFF="$(git diff)"

# Keep macOS private temp directory for permission-sensitive tests (matches scripts/check.sh).
if command -v getconf >/dev/null 2>&1; then
  DARWIN_TMP="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || true)"
  if [[ -n "${DARWIN_TMP}" && -d "${DARWIN_TMP}" ]]; then
    export TMPDIR="${DARWIN_TMP}"
  fi
fi

# Resolve offline test Python command without hardcoding machine paths.
if python3 -c 'import ruff, pytest' >/dev/null 2>&1; then
  PY_TEST=(python3)
elif command -v uv >/dev/null 2>&1; then
  PY_TEST=(uv run --offline --python 3.11 --with-requirements requirements-test.txt python)
else
  printf 'Error: neither python3 (with ruff/pytest) nor uv is available in PATH.\n' >&2
  STEP1_STATUS="FAIL ($((SECONDS - STEP_START))s)"
  fail_and_exit 1
fi

STEP1_STATUS="PASS ($((SECONDS - STEP_START))s)"
printf '==> [Step 1] %s\n\n' "${STEP1_STATUS}"

# Step 2: Hardcoded path static gate
STEP_START="${SECONDS}"
printf '==> [Step 2] hardcoded path gate...\n'
if python3 tools/check_hardcoded_paths.py; then
  STEP2_STATUS="PASS ($((SECONDS - STEP_START))s)"
  printf '==> [Step 2] %s\n\n' "${STEP2_STATUS}"
else
  rc=$?
  STEP2_STATUS="FAIL (exit=${rc}, $((SECONDS - STEP_START))s)"
  printf '==> [Step 2] %s\n' "${STEP2_STATUS}" >&2
  fail_and_exit "${rc}"
fi

# Step 3a: Repo rules linter
STEP_START="${SECONDS}"
printf '==> [Step 3a] lint_repo_rules...\n'
if "${PY_TEST[@]}" tools/lint_repo_rules.py; then
  STEP3A_STATUS="PASS ($((SECONDS - STEP_START))s)"
  printf '==> [Step 3a] %s\n\n' "${STEP3A_STATUS}"
else
  rc=$?
  STEP3A_STATUS="FAIL (exit=${rc}, $((SECONDS - STEP_START))s)"
  printf '==> [Step 3a] %s\n' "${STEP3A_STATUS}" >&2
  fail_and_exit "${rc}"
fi

# Step 3b: Ruff dead-code check
STEP_START="${SECONDS}"
printf '==> [Step 3b] ruff dead-code check...\n'
if "${PY_TEST[@]}" -m ruff check --no-cache --select F401,F841,F811 rebang tools tests; then
  STEP3B_STATUS="PASS ($((SECONDS - STEP_START))s)"
  printf '==> [Step 3b] %s\n\n' "${STEP3B_STATUS}"
else
  rc=$?
  STEP3B_STATUS="FAIL (exit=${rc}, $((SECONDS - STEP_START))s)"
  printf '==> [Step 3b] %s\n' "${STEP3B_STATUS}" >&2
  fail_and_exit "${rc}"
fi

# Step 3c: Node JS unit tests
STEP_START="${SECONDS}"
printf '==> [Step 3c] node --test...\n'
shopt -s nullglob
JS_TESTS=(tests/*.test.js)
shopt -u nullglob
if [[ ${#JS_TESTS[@]} -eq 0 ]]; then
  printf 'Error: no test files matched tests/*.test.js\n' >&2
  STEP3C_STATUS="FAIL ($((SECONDS - STEP_START))s)"
  fail_and_exit 1
fi
if node --test "${JS_TESTS[@]}"; then
  STEP3C_STATUS="PASS ($((SECONDS - STEP_START))s)"
  printf '==> [Step 3c] %s\n\n' "${STEP3C_STATUS}"
else
  rc=$?
  STEP3C_STATUS="FAIL (exit=${rc}, $((SECONDS - STEP_START))s)"
  printf '==> [Step 3c] %s\n' "${STEP3C_STATUS}" >&2
  fail_and_exit "${rc}"
fi

resolve_playwright_pin() {
  if [[ "${PY_TEST[0]}" != "uv" ]]; then
    return 0
  fi
  local uv_cache_dir
  uv_cache_dir="$(uv cache dir)"
  "${PY_TEST[@]}" - "${uv_cache_dir}" <<'PY'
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
    _, ver, _ = candidates[0]
    print(f'playwright=={ver}')
    sys.exit(0)

print(
    f'Error: offline Playwright browser mismatch for playwright=={default_ver} (rev {default_rev})',
    file=sys.stderr,
)
sys.exit(1)
PY
}

collect_fast_pytest_targets() {
  python3 - <<'PY'
from pathlib import Path
import subprocess

core = [
    'tests/test_verify_gate.py',
    'tests/test_repo_rules.py',
    'tests/test_toolchain.py',
    'tests/test_rebang_contract.py',
    'tests/test_rebang_site.py',
    'tests/test_rebang_health.py',
    'tests/test_public_privacy.py',
    'tests/test_private_credentials.py',
    'tests/test_rebang_chinese_publication.py',
]
selected: list[str] = [p for p in core if Path(p).is_file()]
seen = set(selected)

changed: list[str] = []
for cmd in (
    ['git', 'diff', '--name-only', 'origin/main...HEAD'],
    ['git', 'diff', '--name-only'],
    ['git', 'diff', '--cached', '--name-only'],
    ['git', 'ls-files', '--others', '--exclude-standard'],
):
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        changed.extend(line.strip() for line in proc.stdout.splitlines() if line.strip())

all_non_browser = sorted(
    p.as_posix() for p in Path('tests').glob('test_*.py')
    if not p.name.endswith('_browser.py')
)

extra: list[str] = []
for rel in changed:
    p = Path(rel)
    if rel.startswith('tests/test_') and rel.endswith('.py') and not rel.endswith('_browser.py'):
        if p.is_file() and rel not in seen:
            seen.add(rel)
            extra.append(rel)
        continue
    if rel.startswith(('rebang/', 'tools/')) and rel.endswith('.py'):
        stem = p.stem
        if len(stem) >= 4 and stem not in ('__init__', '__main__', 'core', 'common'):
            for candidate in all_non_browser:
                if stem in Path(candidate).stem and candidate not in seen:
                    seen.add(candidate)
                    extra.append(candidate)

# Cap auto-discovered extras so default fast mode stays well within 90s.
selected.extend(extra[:10])
for item in selected:
    print(item)
PY
}

# Step 3d / 3e: Pytest (fast core+changed vs --full)
STEP_START="${SECONDS}"
if [[ "${MODE}" == "full" ]]; then
  printf '==> [Step 3d] pytest (full offline suite including browser tests)...\n'
  if ! PW_PIN="$(resolve_playwright_pin)"; then
    STEP3D_STATUS="FAIL ($((SECONDS - STEP_START))s)"
    STEP3E_STATUS="FAIL (playwright pin resolution failed)"
    fail_and_exit 1
  fi
  FULL_PYTEST_CMD=("${PY_TEST[@]}")
  if [[ -n "${PW_PIN}" && "${PY_TEST[0]}" == "uv" ]]; then
    FULL_PYTEST_CMD=(uv run --offline --python 3.11 --with-requirements requirements-test.txt --with "${PW_PIN}" python)
  fi
  if "${FULL_PYTEST_CMD[@]}" -m pytest -q -rs; then
    STEP3D_STATUS="PASS ($((SECONDS - STEP_START))s)"
    STEP3E_STATUS="PASS (included in --full)"
    printf '==> [Step 3d] %s\n\n' "${STEP3D_STATUS}"
  else
    rc=$?
    STEP3D_STATUS="FAIL (exit=${rc}, $((SECONDS - STEP_START))s)"
    STEP3E_STATUS="FAIL (in --full)"
    printf '==> [Step 3d] %s\n' "${STEP3D_STATUS}" >&2
    fail_and_exit "${rc}"
  fi
else
  printf '==> [Step 3d] pytest (fast core + changed offline suite)...\n'
  FAST_TARGETS=()
  while IFS= read -r target; do
    [[ -n "${target}" ]] && FAST_TARGETS+=("${target}")
  done < <(collect_fast_pytest_targets)
  if [[ ${#FAST_TARGETS[@]} -eq 0 ]]; then
    printf 'Error: no fast pytest targets discovered\n' >&2
    STEP3D_STATUS="FAIL ($((SECONDS - STEP_START))s)"
    fail_and_exit 1
  fi
  printf '    targets (%s): %s\n' "${#FAST_TARGETS[@]}" "${FAST_TARGETS[*]}"
  if "${PY_TEST[@]}" -m pytest -q -rs "${FAST_TARGETS[@]}"; then
    STEP3D_STATUS="PASS (${#FAST_TARGETS[@]} files, $((SECONDS - STEP_START))s)"
    STEP3E_STATUS="SKIPPED (fast mode; pass --full for full suite)"
    printf '==> [Step 3d] %s\n' "${STEP3D_STATUS}"
    printf '==> [Step 3e] browser/full suite: %s\n\n' "${STEP3E_STATUS}"
  else
    rc=$?
    STEP3D_STATUS="FAIL (exit=${rc}, $((SECONDS - STEP_START))s)"
    printf '==> [Step 3d] %s\n' "${STEP3D_STATUS}" >&2
    fail_and_exit "${rc}"
  fi
fi

# Step 4: Lightweight offline contract & static template integrity smoke test in isolated /tmp
STEP_START="${SECONDS}"
printf '==> [Step 4] isolated /tmp offline contract & template smoke...\n'
SMOKE_DIR="$(mktemp -d /tmp/shiguang-hot-verify.XXXXXX)"
mkdir -p "${SMOKE_DIR}/empty-in" "${SMOKE_DIR}/hot" "${SMOKE_DIR}/brief"
if python3 -m rebang.site \
    --fixture \
    --in "${SMOKE_DIR}/empty-in" \
    --out "${SMOKE_DIR}/site-v11" \
    --hot-archive "${SMOKE_DIR}/hot" \
    --brief-archive "${SMOKE_DIR}/brief" \
    --translate-store "${SMOKE_DIR}/missing.sqlite3" \
    --translate-log "${SMOKE_DIR}/missing.log" > "${SMOKE_DIR}/build-report.json" \
  && python3 - "${SMOKE_DIR}" <<'PY'
import json
from pathlib import Path
import sys

smoke = Path(sys.argv[1])
site = smoke / 'site-v11'
report = json.loads((smoke / 'build-report.json').read_text(encoding='utf-8'))

assert report.get('fallback_fixture') is True, report
assert report.get('archive') == 'ok', report
assert report.get('hotsearch', {}).get('errors') == [], report
for entry in report.get('files', []):
    assert entry.get('errors') == [], entry

required_static = ('index.html', 'app.js', 'app.css', 'lib.js', 'manifest.webmanifest')
for name in required_static:
    asset = site / name
    assert asset.is_file() and asset.stat().st_size > 0, f'missing or empty asset: {name}'

html = (site / 'index.html').read_text(encoding='utf-8')
for needle in ('app.css', 'app.js', 'noindex,nofollow'):
    assert needle in html, f'index.html missing {needle}'

required_json = (
    'meta.json',
    'health.json',
    'hotsearch.json',
    'bloggers.json',
    'id-index.json',
    'search-index.json',
    'x-handles.json',
)
for name in required_json:
    raw = (site / 'data' / name).read_text(encoding='utf-8')
    parsed = json.loads(raw)
    assert isinstance(parsed, dict), f'data/{name} must be a JSON object'
    assert '/Users/' not in raw, f'personal path leaked into data/{name}'

meta = json.loads((site / 'data' / 'meta.json').read_text(encoding='utf-8'))
assert meta.get('schema') == 'rebang.site-meta/1', meta
assert meta.get('fixture') is True, meta
assert len(meta.get('channels', [])) == 5, meta
print(f'contract smoke ok (news={report["news"]}, posts={report["posts"]}, channels={len(meta["channels"])})')
PY
then
  rm -rf "${SMOKE_DIR}"
  SMOKE_DIR=""
  STEP4_STATUS="PASS ($((SECONDS - STEP_START))s)"
  printf '==> [Step 4] %s\n\n' "${STEP4_STATUS}"
else
  rc=$?
  STEP4_STATUS="FAIL (exit=${rc}, $((SECONDS - STEP_START))s)"
  printf '==> [Step 4] %s\n' "${STEP4_STATUS}" >&2
  fail_and_exit "${rc}"
fi

AFTER_STATUS="$(git status --porcelain)"
AFTER_DIFF="$(git diff)"
if [[ "${AFTER_STATUS}" != "${BEFORE_STATUS}" || "${AFTER_DIFF}" != "${BEFORE_DIFF}" ]]; then
  TREE_STATUS="CHANGED (unexpected dirty tree)"
  printf 'Error: working tree changed during verify.sh execution.\n' >&2
  fail_and_exit 1
fi
TREE_STATUS="unchanged"
OVERALL_STATUS="PASS"
print_summary
