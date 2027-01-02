#!/usr/bin/env bash
# Independent SHA-pinned deploy & atomic rollback for Shiguang favorites vault on DO (item:925 L3).
#
# Decoupled from Mini's --code-sha public site publisher.
# Hard guarantees (B1/B2/B4):
#   - NEVER modifies, overwrites, or deletes /srv/shiguang-fav/db/favorites.sqlite3 or auth/owner.json.
#   - Strictly binds deployed code to the approved 40-hex commit SHA:
#       * Git dir source: verifies `git rev-parse HEAD == --sha` and clean worktree, then stages via `git archive`.
#       * Tarball source: requires `--source-sha256 <64-hex>` and safe member validation before extraction.
#   - Writes and verifies a cryptographic RELEASE_MANIFEST.sha256 on every deploy, reuse, and rollback.
#   - Verifies Unix socket & parent dir permissions/group (sgfav:www-data 0750/0660) and probes as www-data
#     when invoked as root so root privileges never mask nginx 502 permission errors.
#
# Usage:
#   deploy/fav-do-deploy.sh deploy --sha <40-hex-sha> --source <git-dir|tar.gz> [--source-sha256 <64-hex>] [options]
#   deploy/fav-do-deploy.sh rollback <prev-40-hex-sha> [options]
#   deploy/fav-do-deploy.sh status [options]
set -euo pipefail
umask 022

OPT_DIR=/opt/shiguang-fav
SOCKET_PATH=/run/shiguang-fav/api.sock
TCP_HEALTH_URL=""
PYTHON_BIN=/usr/bin/python3
SERVICE_NAME=shiguang-fav.service
HEALTH_TIMEOUT=15
EXPECTED_SOCKET_GROUP=""
EXPECTED_SOCKET_GROUP_SET=0
PROBE_USER=""
PROBE_USER_SET=0
DRY_RUN=0
SKIP_SYSTEMCTL=0
SKIP_HEALTHCHECK=0
ALLOW_NON_ROOT=0

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 2
}

info() {
  printf '[fav-do-deploy] %s\n' "$*"
}

usage() {
  cat <<'EOF'
Usage:
  fav-do-deploy.sh deploy --sha <40-hex-sha> --source <git-dir|tar.gz> [--source-sha256 <64-hex>] [options]
  fav-do-deploy.sh rollback <prev-40-hex-sha> [options]
  fav-do-deploy.sh status [options]

Options:
  --source-sha256 HEX         Required when --source is a tarball (64 lowercase hex SHA-256)
  --opt-dir PATH              Release root (default: /opt/shiguang-fav; NEVER /var/www)
  --socket PATH               Unix socket for health probe (default: /run/shiguang-fav/api.sock)
  --expected-socket-group GRP Expected GID group for socket dir & socket (default: www-data in prod)
  --probe-user USER           Drop privileges to USER for socket probe when root (default: www-data in prod)
  --tcp-health-url URL        Loopback TCP health URL instead of Unix socket (for testing only)
  --python PATH               Python 3.10+ interpreter (default: /usr/bin/python3)
  --health-timeout SEC        Seconds to wait for /api/fav/v1/auth/status (default: 15)
  --skip-systemctl            Skip systemctl restart (for staging/offline testing)
  --skip-healthcheck          Skip HTTP health probe (for staging/offline testing)
  --allow-non-root            Skip root UID & chown root:root (for offline testing only)
  --dry-run                   Validate inputs without mutating releases or symlinks
  -h, --help                  Show this help message
EOF
}

validate_sha() {
  local sha="$1"
  if ! printf '%s\n' "${sha}" | grep -Eq '^[0-9a-f]{40}$'; then
    die "invalid commit SHA (expected exact 40 lowercase hex chars): ${sha}"
  fi
}

validate_sha256() {
  local digest="$1"
  if ! printf '%s\n' "${digest}" | grep -Eq '^[0-9a-f]{64}$'; then
    die "invalid --source-sha256 (expected exact 64 lowercase hex chars): ${digest}"
  fi
}

reject_forbidden_path() {
  local label="$1"
  local raw="$2"
  [[ -n "${raw}" ]] || die "${label}: path must not be empty"
  [[ "${raw}" == /* ]] || die "${label}: must be an absolute path: ${raw}"
  local norm
  norm="$("${PYTHON_BIN}" -I -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${raw}" 2>/dev/null || printf '%s' "${raw}")"
  case "${raw}" in
    /var/www|/var/www/*|/srv/shiguang-fav/db|/srv/shiguang-fav/db/*|/srv/shiguang-fav/auth|/srv/shiguang-fav/auth/*|/srv/shiguang/hot/db|/srv/shiguang/hot/db/*|/srv/shiguang/hot/auth|/srv/shiguang/hot/auth/*|/var/lib/shiguang-backups|/var/lib/shiguang-backups/*|/etc/shiguang-hot|/etc/shiguang-hot/*)
      die "${label}: forbidden path: ${raw}"
      ;;
  esac
  case "${norm}" in
    /var/www|/var/www/*|/private/var/www|/private/var/www/*|/srv/shiguang-fav/db|/srv/shiguang-fav/db/*|/srv/shiguang-fav/auth|/srv/shiguang-fav/auth/*|/srv/shiguang/hot/db|/srv/shiguang/hot/db/*|/srv/shiguang/hot/auth|/srv/shiguang/hot/auth/*|/var/lib/shiguang-backups|/var/lib/shiguang-backups/*|/etc/shiguang-hot|/etc/shiguang-hot/*)
      die "${label}: forbidden resolved path: ${norm}"
      ;;
  esac
}

verify_python_runtime() {
  command -v "${PYTHON_BIN}" >/dev/null 2>&1 || die "python not found: ${PYTHON_BIN}"
  "${PYTHON_BIN}" -I -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "python must be >= 3.10: ${PYTHON_BIN}"
}

compile_release_tree() {
  local rel_dir="$1"
  [[ -f "${rel_dir}/rebang/fav_server/cli.py" ]] || die "release missing rebang/fav_server/cli.py: ${rel_dir}"
  [[ -f "${rel_dir}/tools/fav_server_entry.py" ]] || die "release missing tools/fav_server_entry.py: ${rel_dir}"
  [[ -f "${rel_dir}/tools/fav_backup_do.py" ]] || die "release missing tools/fav_backup_do.py: ${rel_dir}"
  [[ -f "${rel_dir}/tools/verify_fav_restore.py" ]] || die "release missing tools/verify_fav_restore.py: ${rel_dir}"
  # Compile in-memory without writing .pyc files into the immutable release directory.
  "${PYTHON_BIN}" -I -B - "${rel_dir}" <<'PY'
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
py_files = sorted(root.rglob('*.py'))
if not py_files:
    raise SystemExit('no python files found in release')
for path in py_files:
    source = path.read_text(encoding='utf-8')
    compile(source, str(path), 'exec')
PY
}

write_release_manifest() {
  local rel_dir="$1"
  "${PYTHON_BIN}" -I -B - "${rel_dir}" <<'PY'
import hashlib
import os
import pathlib
import stat
import sys

root = pathlib.Path(sys.argv[1])
lines = []
for dirpath, dirnames, filenames in os.walk(root):
    dirnames.sort()
    for name in sorted(filenames):
        p = pathlib.Path(dirpath) / name
        rel = p.relative_to(root).as_posix()
        if rel == 'RELEASE_MANIFEST.sha256':
            continue
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise SystemExit(f'non-regular file in release staging: {rel}')
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f'{digest}  {rel}\n')
(root / 'RELEASE_MANIFEST.sha256').write_text(''.join(lines), encoding='utf-8')
PY
}

verify_release_manifest() {
  local rel_dir="$1"
  local expected_sha="$2"
  "${PYTHON_BIN}" -I -B - "${rel_dir}" "${expected_sha}" <<'PY'
import hashlib
import os
import pathlib
import re
import stat
import sys

root = pathlib.Path(sys.argv[1])
expected_sha = sys.argv[2]

sha_file = root / 'RELEASE_SHA'
manifest_file = root / 'RELEASE_MANIFEST.sha256'
for req in (sha_file, manifest_file):
    try:
        st = os.lstat(req)
    except OSError:
        raise SystemExit(f'release integrity check failed: missing {req.name}') from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise SystemExit(f'release integrity check failed: {req.name} is not a regular file')

recorded_sha = sha_file.read_text(encoding='utf-8').strip()
if recorded_sha != expected_sha:
    raise SystemExit(f'release SHA mismatch: RELEASE_SHA={recorded_sha!r} != expected {expected_sha!r}')

line_re = re.compile(r'^([0-9a-f]{64})  (.+)$')
expected_map = {}
for raw_line in manifest_file.read_text(encoding='utf-8').splitlines():
    if not raw_line.strip():
        continue
    m = line_re.fullmatch(raw_line)
    if not m:
        raise SystemExit(f'malformed manifest entry: {raw_line!r}')
    digest, rel = m.group(1), m.group(2)
    if rel in expected_map or rel.startswith('/') or '..' in pathlib.PurePosixPath(rel).parts:
        raise SystemExit(f'unsafe or duplicate manifest path: {rel!r}')
    expected_map[rel] = digest

if 'RELEASE_SHA' not in expected_map or 'tools/fav_server_entry.py' not in expected_map:
    raise SystemExit('release manifest missing required entries')

actual_files = set()
for dirpath, dirnames, filenames in os.walk(root):
    for d in list(dirnames):
        dp = pathlib.Path(dirpath) / d
        if os.path.islink(dp):
            raise SystemExit(f'unexpected symlink directory in release: {dp.relative_to(root)}')
    for name in filenames:
        p = pathlib.Path(dirpath) / name
        rel = p.relative_to(root).as_posix()
        if rel == 'RELEASE_MANIFEST.sha256':
            continue
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise SystemExit(f'unexpected non-regular file in release: {rel}')
        actual_files.add(rel)

missing = sorted(set(expected_map) - actual_files)
extra = sorted(actual_files - set(expected_map))
if missing:
    raise SystemExit(f'release missing manifest files: {missing}')
if extra:
    raise SystemExit(f'release contains unlisted/tampered files: {extra}')

for rel, exp_digest in sorted(expected_map.items()):
    got_digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()
    if got_digest != exp_digest:
        raise SystemExit(f'release file checksum mismatch (tampered): {rel}')
PY
}

atomic_switch_current() {
  local target_rel="$1"
  local current_link="${OPT_DIR}/current"
  "${PYTHON_BIN}" -I -B - "${OPT_DIR}" "${target_rel}" "${current_link}" <<'PY'
import os
import secrets
import sys
from pathlib import Path

opt_dir = Path(sys.argv[1])
target = sys.argv[2]
current_link = Path(sys.argv[3])
tmp_link = opt_dir / f'.current.next.{secrets.token_hex(6)}'
os.symlink(target, tmp_link)
try:
    os.replace(tmp_link, current_link)
except BaseException:
    try:
        tmp_link.unlink()
    except OSError:
        pass
    raise
PY
}

probe_health() {
  if [[ "${SKIP_HEALTHCHECK}" == "1" ]]; then
    info "health probe skipped (--skip-healthcheck)"
    return 0
  fi

  local exp_group="${EXPECTED_SOCKET_GROUP}"
  local probe_usr="${PROBE_USER}"
  if [[ "${ALLOW_NON_ROOT}" == "0" ]]; then
    [[ "${EXPECTED_SOCKET_GROUP_SET}" == "1" ]] || exp_group="www-data"
    [[ "${PROBE_USER_SET}" == "1" ]] || probe_usr="www-data"
  fi

  "${PYTHON_BIN}" -I -B - "${SOCKET_PATH}" "${TCP_HEALTH_URL}" "${HEALTH_TIMEOUT}" "${exp_group}" "${probe_usr}" <<'PY'
import grp
import http.client
import json
import os
import pwd
import socket
import stat
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sock_path = sys.argv[1]
tcp_url = sys.argv[2]
timeout_s = max(1, int(sys.argv[3]))
expected_group = sys.argv[4].strip()
probe_user = sys.argv[5].strip()
deadline = time.monotonic() + timeout_s
last_err = 'no response'


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = 3.0) -> None:
        super().__init__('localhost', timeout=timeout)
        self._path = path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def verify_socket_permissions(path_str: str) -> str | None:
    p = Path(path_str)
    try:
        dir_st = os.lstat(p.parent)
    except OSError as exc:
        return f'cannot stat socket dir {p.parent}: {exc}'
    if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
        return f'socket parent is not a real directory: {p.parent}'
    dir_mode = stat.S_IMODE(dir_st.st_mode)
    if (dir_mode & 0o050) != 0o050:
        return f'socket dir {p.parent} mode {oct(dir_mode)} blocks group traverse (nginx would 502)'
    if (dir_mode & 0o002) != 0:
        return f'socket dir {p.parent} mode {oct(dir_mode)} is world-writable'

    try:
        sock_st = os.lstat(p)
    except OSError as exc:
        return f'cannot stat socket {p}: {exc}'
    if not stat.S_ISSOCK(sock_st.st_mode):
        return f'not a Unix socket: {p}'
    sock_mode = stat.S_IMODE(sock_st.st_mode)
    if (sock_mode & 0o060) != 0o060:
        return f'socket {p} mode {oct(sock_mode)} blocks group read/write (nginx would 502)'
    if (sock_mode & 0o007) != 0:
        return f'socket {p} mode {oct(sock_mode)} must not be world-accessible'

    if expected_group:
        try:
            exp_gid = grp.getgrnam(expected_group).gr_gid
        except KeyError:
            return f'expected socket group not found: {expected_group}'
        if dir_st.st_gid != exp_gid:
            return f'socket dir {p.parent} gid={dir_st.st_gid} != {expected_group}({exp_gid}) (nginx would 502)'
        if sock_st.st_gid != exp_gid:
            return f'socket {p} gid={sock_st.st_gid} != {expected_group}({exp_gid}) (nginx would 502)'
    return None


dropped = False
while time.monotonic() <= deadline:
    conn = None
    try:
        if tcp_url:
            parts = urlsplit(tcp_url)
            host = parts.hostname or '127.0.0.1'
            if host not in ('127.0.0.1', 'localhost', '::1'):
                raise SystemExit(f'refusing non-loopback health URL: {tcp_url}')
            port = parts.port or 80
            path = parts.path or '/api/fav/v1/auth/status'
            conn = http.client.HTTPConnection(host, port, timeout=3.0)
            conn.request('GET', path, headers={'Host': 'news.kwinweng.com'})
        else:
            perm_err = verify_socket_permissions(sock_path)
            if perm_err is not None:
                last_err = perm_err
                time.sleep(0.3)
                continue
            # B2: When running as root, drop privileges to nginx worker user (www-data) before
            # connecting so root permissions can never mask a 502 socket access failure.
            if not dropped and probe_user and os.geteuid() == 0:
                pw = pwd.getpwnam(probe_user)
                os.setgroups([])
                os.setgid(pw.pw_gid)
                os.setuid(pw.pw_uid)
                dropped = True
            conn = UnixHTTPConnection(sock_path, timeout=3.0)
            conn.request('GET', '/api/fav/v1/auth/status', headers={'Host': 'news.kwinweng.com'})
        resp = conn.getresponse()
        body = resp.read(4096)
        if resp.status == 200:
            doc = json.loads(body.decode('utf-8'))
            if isinstance(doc, dict) and 'authenticated' in doc:
                who = probe_user if dropped else f'uid={os.geteuid()}'
                print(f'health ok ({who}): status=200 authenticated={doc["authenticated"]}')
                raise SystemExit(0)
            last_err = f'unexpected JSON body: {doc!r}'
        else:
            last_err = f'HTTP {resp.status}'
    except Exception as exc:
        last_err = f'{type(exc).__name__}: {exc}'
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    time.sleep(0.3)

print(f'ERROR: health probe failed after {timeout_s}s: {last_err}', file=sys.stderr)
raise SystemExit(1)
PY
}

verify_git_source_matches_sha() {
  local sha="$1"
  local src="$2"
  command -v git >/dev/null 2>&1 || die "git is required when --source is a directory"
  local inside
  inside="$(git -C "${src}" rev-parse --is-inside-work-tree 2>/dev/null || true)"
  [[ "${inside}" == "true" ]] || die "directory --source must be a verified git repository (refusing unverified dir): ${src}"

  local head_sha
  head_sha="$(git -C "${src}" rev-parse --verify HEAD 2>/dev/null || true)"
  [[ "${head_sha}" == "${sha}" ]] \
    || die "REFUSED: git HEAD (${head_sha:-unknown}) does not match requested --sha (${sha})"

  local dirty
  dirty="$(git -C "${src}" status --porcelain --untracked-files=all 2>/dev/null || true)"
  if [[ -n "${dirty}" ]]; then
    die "REFUSED: git worktree is dirty or has untracked files; commit and review before deploying ${sha}"
  fi
}

stage_from_tarball() {
  local sha="$1"
  local src="$2"
  local source_sha256="$3"
  local stage_dir="$4"

  [[ -n "${source_sha256}" ]] || die "REFUSED: tarball --source requires --source-sha256 <64-hex> to bind approved archive"
  validate_sha256 "${source_sha256}"

  "${PYTHON_BIN}" -I -B - "${src}" "${source_sha256}" "${sha}" "${stage_dir}" <<'PY'
import hashlib
import os
import pathlib
import re
import shutil
import sys
import tarfile

tar_path = pathlib.Path(sys.argv[1])
expected_sha256 = sys.argv[2]
expected_commit = sys.argv[3]
stage_dir = pathlib.Path(sys.argv[4])

# 1. Verify exact SHA-256 of the tarball BEFORE inspecting or extracting
h = hashlib.sha256()
with tar_path.open('rb') as fh:
    while True:
        chunk = fh.read(65536)
        if not chunk:
            break
        h.update(chunk)
got_sha256 = h.hexdigest()
if got_sha256 != expected_sha256:
    raise SystemExit(f'REFUSED: tarball sha256 mismatch: got {got_sha256} != expected {expected_sha256}')

hex40_re = re.compile(r'^[0-9a-f]{40}$')
allowed_exact = {
    'rebang/__init__.py',
    'tools/fav_server_entry.py',
    'tools/fav_backup_do.py',
    'tools/verify_fav_restore.py',
}

with tarfile.open(tar_path, 'r:*') as tf:
    # If archive was created by `git archive`, pax global header carries the commit SHA
    pax_comment = (tf.pax_headers or {}).get('comment', '').strip()
    if pax_comment and hex40_re.fullmatch(pax_comment) and pax_comment != expected_commit:
        raise SystemExit(
            f'REFUSED: git archive commit header {pax_comment} != requested --sha {expected_commit}'
        )

    members = tf.getmembers()
    if not members:
        raise SystemExit('REFUSED: empty archive')

    # Validate every archive member path before extracting anything (N9)
    normalized: list[tuple[tarfile.TarInfo, pathlib.PurePosixPath]] = []
    top_dirs: set[str] = set()
    for m in members:
        raw_name = m.name.lstrip('./') if m.name.startswith('./') else m.name
        if not raw_name or raw_name == '.':
            continue
        if raw_name.startswith('/'):
            raise SystemExit(f'REFUSED: absolute path in archive: {m.name}')
        pp = pathlib.PurePosixPath(raw_name)
        if '..' in pp.parts:
            raise SystemExit(f'REFUSED: path traversal in archive: {m.name}')
        if m.issym() or m.islnk() or m.isdev() or m.isfifo():
            raise SystemExit(f'REFUSED: unsafe link/special member in archive: {m.name}')
        top_dirs.add(pp.parts[0])
        normalized.append((m, pp))

    strip_prefix = len(top_dirs) == 1 and next(iter(top_dirs)) not in ('rebang', 'tools')
    extracted: set[str] = set()
    for m, pp in normalized:
        if not m.isfile():
            continue
        rel_parts = pp.parts[1:] if strip_prefix else pp.parts
        if not rel_parts:
            continue
        rel = pathlib.PurePosixPath(*rel_parts).as_posix()
        in_fav_server = (
            len(rel_parts) >= 3
            and rel_parts[0] == 'rebang'
            and rel_parts[1] == 'fav_server'
            and rel.endswith('.py')
            and '__pycache__' not in rel_parts
        )
        if rel not in allowed_exact and not in_fav_server:
            continue
        dest = stage_dir / pathlib.Path(*rel_parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src_fh = tf.extractfile(m)
        if src_fh is None:
            raise SystemExit(f'failed to read archive member: {m.name}')
        with src_fh, dest.open('wb') as out_fh:
            shutil.copyfileobj(src_fh, out_fh)
        extracted.add(rel)

    required = {'rebang/fav_server/cli.py', 'tools/fav_server_entry.py', 'tools/fav_backup_do.py', 'tools/verify_fav_restore.py'}
    missing = sorted(required - extracted)
    if missing:
        raise SystemExit(f'REFUSED: archive missing required files: {missing}')
    if 'rebang/__init__.py' not in extracted:
        init_p = stage_dir / 'rebang' / '__init__.py'
        init_p.parent.mkdir(parents=True, exist_ok=True)
        init_p.write_text('', encoding='utf-8')
PY
}

stage_release_from_source() {
  local sha="$1"
  local src="$2"
  local source_sha256="$3"
  local releases_dir="${OPT_DIR}/releases"
  local final_dir="${releases_dir}/${sha}"

  mkdir -p "${releases_dir}"
  if [[ -d "${final_dir}" ]]; then
    info "release ${sha} already exists at ${final_dir}; verifying manifest & syntax integrity"
    verify_release_manifest "${final_dir}" "${sha}"
    compile_release_tree "${final_dir}"
    return 0
  fi

  local stage_dir
  stage_dir="$(mktemp -d "${releases_dir}/.stage-${sha}.XXXXXX")"
  cleanup_stage() {
    [[ -n "${stage_dir:-}" && -d "${stage_dir}" ]] && rm -rf "${stage_dir}"
  }
  trap cleanup_stage EXIT

  if [[ -f "${src}" ]]; then
    stage_from_tarball "${sha}" "${src}" "${source_sha256}" "${stage_dir}"
  elif [[ -d "${src}" ]]; then
    verify_git_source_matches_sha "${sha}" "${src}"
    local archive_paths=(rebang/fav_server tools/fav_server_entry.py tools/fav_backup_do.py tools/verify_fav_restore.py)
    if git -C "${src}" cat-file -e "${sha}:rebang/__init__.py" 2>/dev/null; then
      archive_paths=(rebang/__init__.py "${archive_paths[@]}")
    fi
    git -C "${src}" archive --format=tar "${sha}" -- "${archive_paths[@]}" | tar -xf - -C "${stage_dir}"
    if [[ ! -f "${stage_dir}/rebang/__init__.py" ]]; then
      : > "${stage_dir}/rebang/__init__.py"
    fi
    find "${stage_dir}" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
  else
    die "source not found: ${src}"
  fi

  printf '%s\n' "${sha}" > "${stage_dir}/RELEASE_SHA"
  compile_release_tree "${stage_dir}"
  write_release_manifest "${stage_dir}"
  verify_release_manifest "${stage_dir}" "${sha}"

  find "${stage_dir}" -type d -exec chmod 0755 {} +
  find "${stage_dir}" -type f -exec chmod 0644 {} +
  chmod 0755 "${stage_dir}/tools/fav_server_entry.py" "${stage_dir}/tools/fav_backup_do.py" "${stage_dir}/tools/verify_fav_restore.py"
  if [[ "${ALLOW_NON_ROOT}" == "0" ]]; then
    chown -R root:root "${stage_dir}"
  fi

  mv "${stage_dir}" "${final_dir}"
  stage_dir=""
  trap - EXIT
}

restart_service() {
  if [[ "${SKIP_SYSTEMCTL}" == "1" ]]; then
    info "systemctl restart skipped (--skip-systemctl)"
    return 0
  fi
  systemctl restart "${SERVICE_NAME}"
}

cmd_deploy() {
  local sha=""
  local src=""
  local source_sha256=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --sha) [[ $# -ge 2 ]] || die "missing value for --sha"; sha="$2"; shift 2 ;;
      --source) [[ $# -ge 2 ]] || die "missing value for --source"; src="$2"; shift 2 ;;
      --source-sha256) [[ $# -ge 2 ]] || die "missing value for --source-sha256"; source_sha256="$2"; shift 2 ;;
      --opt-dir) [[ $# -ge 2 ]] || die "missing value for --opt-dir"; OPT_DIR="$2"; shift 2 ;;
      --socket) [[ $# -ge 2 ]] || die "missing value for --socket"; SOCKET_PATH="$2"; shift 2 ;;
      --expected-socket-group) [[ $# -ge 2 ]] || die "missing value for --expected-socket-group"; EXPECTED_SOCKET_GROUP="$2"; EXPECTED_SOCKET_GROUP_SET=1; shift 2 ;;
      --probe-user) [[ $# -ge 2 ]] || die "missing value for --probe-user"; PROBE_USER="$2"; PROBE_USER_SET=1; shift 2 ;;
      --tcp-health-url) [[ $# -ge 2 ]] || die "missing value for --tcp-health-url"; TCP_HEALTH_URL="$2"; shift 2 ;;
      --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON_BIN="$2"; shift 2 ;;
      --health-timeout) [[ $# -ge 2 ]] || die "missing value for --health-timeout"; HEALTH_TIMEOUT="$2"; shift 2 ;;
      --skip-systemctl) SKIP_SYSTEMCTL=1; shift ;;
      --skip-healthcheck) SKIP_HEALTHCHECK=1; shift ;;
      --allow-non-root) ALLOW_NON_ROOT=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  validate_sha "${sha}"
  [[ -n "${src}" ]] || die "missing required --source <git-dir|tar.gz>"
  verify_python_runtime
  reject_forbidden_path "opt-dir" "${OPT_DIR}"
  reject_forbidden_path "socket" "${SOCKET_PATH}"

  if [[ -d "${src}" ]]; then
    verify_git_source_matches_sha "${sha}" "${src}"
  elif [[ -f "${src}" ]]; then
    [[ -n "${source_sha256}" ]] || die "REFUSED: tarball --source requires --source-sha256 <64-hex>"
    validate_sha256 "${source_sha256}"
  else
    die "source not found: ${src}"
  fi

  if [[ "${DRY_RUN}" == "1" ]]; then
    info "DRY-RUN deploy: sha=${sha} source=${src} opt_dir=${OPT_DIR} (DB untouched)"
    return 0
  fi
  if [[ "${ALLOW_NON_ROOT}" == "0" && "$(id -u)" -ne 0 ]]; then
    die "deploy must be run as root (or pass --dry-run)"
  fi

  local prev_target=""
  if [[ -L "${OPT_DIR}/current" ]]; then
    prev_target="$(readlink "${OPT_DIR}/current")"
  fi

  stage_release_from_source "${sha}" "${src}" "${source_sha256}"
  atomic_switch_current "releases/${sha}"

  if ! restart_service || ! probe_health; then
    if [[ -n "${prev_target}" ]]; then
      info "WARN: deploy health check failed; automatically reverting current -> ${prev_target}"
      atomic_switch_current "${prev_target}"
      restart_service || true
    fi
    die "deploy failed for sha=${sha}; check service logs"
  fi
  info "deployed sha=${sha} current=$(readlink "${OPT_DIR}/current")"
}

cmd_rollback() {
  [[ $# -ge 1 ]] || die "usage: fav-do-deploy.sh rollback <prev-40-hex-sha> [options]"
  local prev_sha="$1"
  shift

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --opt-dir) [[ $# -ge 2 ]] || die "missing value for --opt-dir"; OPT_DIR="$2"; shift 2 ;;
      --socket) [[ $# -ge 2 ]] || die "missing value for --socket"; SOCKET_PATH="$2"; shift 2 ;;
      --expected-socket-group) [[ $# -ge 2 ]] || die "missing value for --expected-socket-group"; EXPECTED_SOCKET_GROUP="$2"; EXPECTED_SOCKET_GROUP_SET=1; shift 2 ;;
      --probe-user) [[ $# -ge 2 ]] || die "missing value for --probe-user"; PROBE_USER="$2"; PROBE_USER_SET=1; shift 2 ;;
      --tcp-health-url) [[ $# -ge 2 ]] || die "missing value for --tcp-health-url"; TCP_HEALTH_URL="$2"; shift 2 ;;
      --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON_BIN="$2"; shift 2 ;;
      --health-timeout) [[ $# -ge 2 ]] || die "missing value for --health-timeout"; HEALTH_TIMEOUT="$2"; shift 2 ;;
      --skip-systemctl) SKIP_SYSTEMCTL=1; shift ;;
      --skip-healthcheck) SKIP_HEALTHCHECK=1; shift ;;
      --allow-non-root) ALLOW_NON_ROOT=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  validate_sha "${prev_sha}"
  verify_python_runtime
  reject_forbidden_path "opt-dir" "${OPT_DIR}"
  reject_forbidden_path "socket" "${SOCKET_PATH}"

  local target_dir="${OPT_DIR}/releases/${prev_sha}"
  [[ -d "${target_dir}" ]] || die "previous release not found: ${target_dir}"
  verify_release_manifest "${target_dir}" "${prev_sha}"
  compile_release_tree "${target_dir}"

  if [[ "${DRY_RUN}" == "1" ]]; then
    info "DRY-RUN rollback: would switch ${OPT_DIR}/current -> releases/${prev_sha} (DB untouched)"
    return 0
  fi
  if [[ "${ALLOW_NON_ROOT}" == "0" && "$(id -u)" -ne 0 ]]; then
    die "rollback must be run as root (or pass --dry-run)"
  fi

  atomic_switch_current "releases/${prev_sha}"
  restart_service
  probe_health
  info "rolled back to sha=${prev_sha} current=$(readlink "${OPT_DIR}/current")"
}

cmd_status() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --opt-dir) [[ $# -ge 2 ]] || die "missing value for --opt-dir"; OPT_DIR="$2"; shift 2 ;;
      --socket) [[ $# -ge 2 ]] || die "missing value for --socket"; SOCKET_PATH="$2"; shift 2 ;;
      --expected-socket-group) [[ $# -ge 2 ]] || die "missing value for --expected-socket-group"; EXPECTED_SOCKET_GROUP="$2"; EXPECTED_SOCKET_GROUP_SET=1; shift 2 ;;
      --probe-user) [[ $# -ge 2 ]] || die "missing value for --probe-user"; PROBE_USER="$2"; PROBE_USER_SET=1; shift 2 ;;
      --tcp-health-url) [[ $# -ge 2 ]] || die "missing value for --tcp-health-url"; TCP_HEALTH_URL="$2"; shift 2 ;;
      --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON_BIN="$2"; shift 2 ;;
      --health-timeout) [[ $# -ge 2 ]] || die "missing value for --health-timeout"; HEALTH_TIMEOUT="$2"; shift 2 ;;
      --skip-healthcheck) SKIP_HEALTHCHECK=1; shift ;;
      --allow-non-root) ALLOW_NON_ROOT=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  verify_python_runtime
  reject_forbidden_path "opt-dir" "${OPT_DIR}"
  reject_forbidden_path "socket" "${SOCKET_PATH}"
  if [[ -L "${OPT_DIR}/current" ]]; then
    info "current -> $(readlink "${OPT_DIR}/current")"
  else
    info "current symlink not set under ${OPT_DIR}"
  fi
  if [[ -d "${OPT_DIR}/releases" ]]; then
    info "releases: $(ls -1 "${OPT_DIR}/releases" 2>/dev/null | tr '\n' ' ')"
  fi
  probe_health
}

main() {
  if [[ $# -eq 0 ]]; then
    usage >&2
    exit 2
  fi
  case "$1" in
    deploy) shift; cmd_deploy "$@" ;;
    rollback) shift; cmd_rollback "$@" ;;
    status) shift; cmd_status "$@" ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown subcommand: $1 (expected deploy, rollback, or status)" ;;
  esac
}

main "$@"
