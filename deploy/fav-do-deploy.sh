#!/usr/bin/env bash
# Independent SHA-pinned deploy & atomic rollback for Shiguang favorites vault on DO (item:925 L3).
#
# Decoupled from Mini's --code-sha public site publisher.
# NEVER modifies, overwrites, or deletes /srv/shiguang-fav/db/favorites.sqlite3 or auth/owner.json.
#
# Usage:
#   deploy/fav-do-deploy.sh deploy --sha <40-hex-sha> --source <repo-dir-or-tar.gz> [options]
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
  fav-do-deploy.sh deploy --sha <40-hex-sha> --source <dir|tar.gz> [options]
  fav-do-deploy.sh rollback <prev-40-hex-sha> [options]
  fav-do-deploy.sh status [options]

Options:
  --opt-dir PATH         Release root (default: /opt/shiguang-fav; NEVER /var/www)
  --socket PATH          Unix socket for health probe (default: /run/shiguang-fav/api.sock)
  --tcp-health-url URL   Loopback TCP health URL instead of Unix socket (for testing only)
  --python PATH          Python 3.10+ interpreter (default: /usr/bin/python3)
  --health-timeout SEC   Seconds to wait for /api/fav/v1/auth/status (default: 15)
  --skip-systemctl       Skip systemctl restart (for staging/offline testing)
  --skip-healthcheck     Skip HTTP health probe (for staging/offline testing)
  --allow-non-root       Skip root UID & chown root:root (for offline testing only)
  --dry-run              Validate inputs without mutating releases or symlinks
  -h, --help             Show this help message
EOF
}

validate_sha() {
  local sha="$1"
  if ! printf '%s\n' "${sha}" | grep -Eq '^[0-9a-f]{40}$'; then
    die "invalid commit SHA (expected exact 40 lowercase hex chars): ${sha}"
  fi
}

reject_forbidden_path() {
  local label="$1"
  local raw="$2"
  [[ -n "${raw}" ]] || die "${label}: path must not be empty"
  [[ "${raw}" == /* ]] || die "${label}: must be an absolute path: ${raw}"
  local norm
  norm="$("${PYTHON_BIN}" -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${raw}" 2>/dev/null || printf '%s' "${raw}")"
  case "${raw}" in
    /var/www|/var/www/*|/srv/shiguang-fav/db|/srv/shiguang-fav/db/*|/srv/shiguang-fav/auth|/srv/shiguang-fav/auth/*)
      die "${label}: forbidden path: ${raw}"
      ;;
  esac
  case "${norm}" in
    /var/www|/var/www/*|/private/var/www|/private/var/www/*|/srv/shiguang-fav/db|/srv/shiguang-fav/db/*|/srv/shiguang-fav/auth|/srv/shiguang-fav/auth/*)
      die "${label}: forbidden resolved path: ${norm}"
      ;;
  esac
}

verify_python_runtime() {
  command -v "${PYTHON_BIN}" >/dev/null 2>&1 || die "python not found: ${PYTHON_BIN}"
  "${PYTHON_BIN}" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "python must be >= 3.10: ${PYTHON_BIN}"
}

compile_release_tree() {
  local rel_dir="$1"
  [[ -f "${rel_dir}/rebang/fav_server/cli.py" ]] || die "release missing rebang/fav_server/cli.py: ${rel_dir}"
  [[ -f "${rel_dir}/tools/fav_backup_do.py" ]] || die "release missing tools/fav_backup_do.py: ${rel_dir}"
  "${PYTHON_BIN}" -I -B - "${rel_dir}" <<'PY'
import pathlib
import py_compile
import sys

root = pathlib.Path(sys.argv[1])
py_files = sorted(root.rglob('*.py'))
if not py_files:
    raise SystemExit('no python files found in release')
for path in py_files:
    py_compile.compile(str(path), doraise=True)
PY
}

atomic_switch_current() {
  local sha="$1"
  local rel_target="releases/${sha}"
  local current_link="${OPT_DIR}/current"
  "${PYTHON_BIN}" - "${OPT_DIR}" "${rel_target}" "${current_link}" <<'PY'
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
  "${PYTHON_BIN}" -I -B - "${SOCKET_PATH}" "${TCP_HEALTH_URL}" "${HEALTH_TIMEOUT}" <<'PY'
import http.client
import json
import socket
import sys
import time
from urllib.parse import urlsplit

sock_path = sys.argv[1]
tcp_url = sys.argv[2]
timeout_s = max(1, int(sys.argv[3]))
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
            conn = UnixHTTPConnection(sock_path, timeout=3.0)
            conn.request('GET', '/api/fav/v1/auth/status', headers={'Host': 'news.kwinweng.com'})
        resp = conn.getresponse()
        body = resp.read(4096)
        if resp.status == 200:
            doc = json.loads(body.decode('utf-8'))
            if isinstance(doc, dict) and 'authenticated' in doc:
                print(f'health ok: status=200 authenticated={doc["authenticated"]}')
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

stage_release_from_source() {
  local sha="$1"
  local src="$2"
  local releases_dir="${OPT_DIR}/releases"
  local final_dir="${releases_dir}/${sha}"

  mkdir -p "${releases_dir}"
  if [[ -d "${final_dir}" ]]; then
    info "release ${sha} already exists at ${final_dir}; verifying integrity"
    compile_release_tree "${final_dir}"
    return 0
  fi

  local stage_dir
  stage_dir="$(mktemp -d "${releases_dir}/.stage-${sha}.XXXXXX")"
  cleanup_stage() {
    [[ -n "${stage_dir:-}" && -d "${stage_dir}" ]] && rm -rf "${stage_dir}"
  }
  trap cleanup_stage EXIT

  local extract_root="${src}"
  local tmp_extract=""
  if [[ -f "${src}" ]]; then
    # Refuse path traversal or absolute paths in release archive before extracting
    if tar -tzf "${src}" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
      die "refusing archive with unsafe path traversal: ${src}"
    fi
    tmp_extract="$(mktemp -d "${releases_dir}/.extract-${sha}.XXXXXX")"
    tar -xzf "${src}" -C "${tmp_extract}"
    # Handle GitHub/archive single top-level directory or flat layout
    if [[ -d "${tmp_extract}/rebang/fav_server" ]]; then
      extract_root="${tmp_extract}"
    else
      local first_subdir
      first_subdir="$(find "${tmp_extract}" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
      [[ -n "${first_subdir}" && -d "${first_subdir}/rebang/fav_server" ]] \
        || die "tarball missing rebang/fav_server/: ${src}"
      extract_root="${first_subdir}"
    fi
  elif [[ -d "${src}" ]]; then
    [[ -d "${src}/rebang/fav_server" ]] || die "source dir missing rebang/fav_server/: ${src}"
  else
    die "source not found: ${src}"
  fi

  mkdir -p "${stage_dir}/rebang" "${stage_dir}/tools"
  if [[ -f "${extract_root}/rebang/__init__.py" ]]; then
    cp -p "${extract_root}/rebang/__init__.py" "${stage_dir}/rebang/__init__.py"
  else
    : > "${stage_dir}/rebang/__init__.py"
  fi
  cp -R "${extract_root}/rebang/fav_server" "${stage_dir}/rebang/fav_server"
  find "${stage_dir}/rebang/fav_server" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true

  local tool_file
  for tool_file in fav_backup_do.py verify_fav_restore.py; do
    [[ -f "${extract_root}/tools/${tool_file}" ]] || die "source missing tools/${tool_file}"
    cp -p "${extract_root}/tools/${tool_file}" "${stage_dir}/tools/${tool_file}"
  done

  printf '%s\n' "${sha}" > "${stage_dir}/RELEASE_SHA"

  if [[ -n "${tmp_extract}" && -d "${tmp_extract}" ]]; then
    rm -rf "${tmp_extract}"
  fi

  compile_release_tree "${stage_dir}"

  find "${stage_dir}" -type d -exec chmod 0755 {} +
  find "${stage_dir}" -type f -exec chmod 0644 {} +
  chmod 0755 "${stage_dir}/tools/fav_backup_do.py" "${stage_dir}/tools/verify_fav_restore.py"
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
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --sha) [[ $# -ge 2 ]] || die "missing value for --sha"; sha="$2"; shift 2 ;;
      --source) [[ $# -ge 2 ]] || die "missing value for --source"; src="$2"; shift 2 ;;
      --opt-dir) [[ $# -ge 2 ]] || die "missing value for --opt-dir"; OPT_DIR="$2"; shift 2 ;;
      --socket) [[ $# -ge 2 ]] || die "missing value for --socket"; SOCKET_PATH="$2"; shift 2 ;;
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
  [[ -n "${src}" ]] || die "missing required --source <dir|tar.gz>"
  verify_python_runtime
  reject_forbidden_path "opt-dir" "${OPT_DIR}"
  reject_forbidden_path "socket" "${SOCKET_PATH}"

  if [[ "${DRY_RUN}" == "1" ]]; then
    info "DRY-RUN deploy: sha=${sha} source=${src} opt_dir=${OPT_DIR} (DB untouched)"
    return 0
  fi
  if [[ "${ALLOW_NON_ROOT}" == "0" && "$(id -u)" -ne 0 ]]; then
    die "deploy must be run as root (or pass --dry-run)"
  fi

  stage_release_from_source "${sha}" "${src}"
  atomic_switch_current "${sha}"
  restart_service
  probe_health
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
  compile_release_tree "${target_dir}"

  if [[ "${DRY_RUN}" == "1" ]]; then
    info "DRY-RUN rollback: would switch ${OPT_DIR}/current -> releases/${prev_sha} (DB untouched)"
    return 0
  fi
  if [[ "${ALLOW_NON_ROOT}" == "0" && "$(id -u)" -ne 0 ]]; then
    die "rollback must be run as root (or pass --dry-run)"
  fi

  atomic_switch_current "${prev_sha}"
  restart_service
  probe_health
  info "rolled back to sha=${prev_sha} current=$(readlink "${OPT_DIR}/current")"
}

cmd_status() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --opt-dir) [[ $# -ge 2 ]] || die "missing value for --opt-dir"; OPT_DIR="$2"; shift 2 ;;
      --socket) [[ $# -ge 2 ]] || die "missing value for --socket"; SOCKET_PATH="$2"; shift 2 ;;
      --tcp-health-url) [[ $# -ge 2 ]] || die "missing value for --tcp-health-url"; TCP_HEALTH_URL="$2"; shift 2 ;;
      --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON_BIN="$2"; shift 2 ;;
      --skip-healthcheck) SKIP_HEALTHCHECK=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  verify_python_runtime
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
