#!/usr/bin/env bash
# Pull encrypted favorites backups and status.json from DO or usw1 (sgfav-ro via rrsync -ro)
# onto the Mac mini internal disk, verify SHA-256, rotate 7d+4w retention, and check alerts.
#
# Item:925 M7/M8 + usw1 IAP hard rules:
#   - NEVER writes to external disk /Volumes/* (launchd TCC rule).
#   - NEVER writes to public data/health.json (alerts go to private ops state file only).
#   - Default mode (no --iap-* flags): 100% backward-compatible direct SSH pull from DO.
#   - Optional IAP mode (--iap-instance/--iap-zone/--iap-project/--host-key-alias/--iap-credentials-file):
#       * Requires explicit non-default --stage and --state-file so new-host pulls never collide
#         with legacy DO backups or status.json.
#       * Uses SSH -o ProxyCommand with `gcloud compute start-iap-tunnel --listen-on-stdin`,
#         isolated ephemeral 0700 CLOUDSDK_CONFIG, CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE (no key copy),
#         explicit CLOUDSDK_PYTHON >= 3.11, and `env -i` stripping inherited CLOUDSDK_* variables.
#       * Runtime credential/tool/tunnel failures NEVER die before fav_backup_check.py runs, ensuring
#         the private ops state file records healthy=false instead of staying stale green.
#
# Usage:
#   fav_backup_pull.sh [--dry-run] [--skip-rsync] [--stage DIR] [--state-file PATH]
#                      [--remote USER@HOST] [--key PATH] [--known-hosts PATH]
#                      [--iap-instance NAME --iap-zone ZONE --iap-project PROJ
#                       --host-key-alias ALIAS --iap-credentials-file JSON
#                       [--iap-port 22] [--iap-gcloud PATH] [--iap-python PATH]
#                       [--iap-proxy-type TYPE --iap-proxy-address HOST --iap-proxy-port PORT]]
set -euo pipefail
umask 077

BASE="${HOME}/projects/shiguang-news-publish"
DEFAULT_STAGE="${BASE}/fav-backup-stage"
DEFAULT_STATE_FILE="${BASE}/state/fav-backup-ops-status.json"
STAGE_EXPLICIT=0
STATE_FILE_EXPLICIT=0
if [[ -n "${FAV_BACKUP_STAGE:-}" ]]; then
  STAGE="${FAV_BACKUP_STAGE}"
  STAGE_EXPLICIT=1
else
  STAGE="${DEFAULT_STAGE}"
fi
if [[ -n "${FAV_BACKUP_STATE_FILE:-}" ]]; then
  STATE_FILE="${FAV_BACKUP_STATE_FILE}"
  STATE_FILE_EXPLICIT=1
else
  STATE_FILE="${DEFAULT_STATE_FILE}"
fi

PYTHON="${FAV_BACKUP_PYTHON:-/usr/bin/python3}"
RSYNC_BIN="${FAV_BACKUP_RSYNC_BIN:-/usr/bin/rsync}"
SSH_BIN="${FAV_BACKUP_SSH_BIN:-/usr/bin/ssh}"
KNOWN_HOSTS="${FAV_BACKUP_KNOWN_HOSTS:-${HOME}/.ssh/known_hosts}"
CHECK_SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/fav_backup_check.py"
KEY="${FAV_BACKUP_KEY:-${HOME}/.ssh/shiguang_fav_ro_do}"
REMOTE="${FAV_BACKUP_REMOTE:-sgfav-ro@159.65.11.18}"
DRY_RUN=0
SKIP_RSYNC=0

# Optional IAP TCP forwarding mode (default OFF)
IAP_INSTANCE="${FAV_BACKUP_IAP_INSTANCE:-}"
IAP_ZONE="${FAV_BACKUP_IAP_ZONE:-}"
IAP_PROJECT="${FAV_BACKUP_IAP_PROJECT:-}"
IAP_PORT="${FAV_BACKUP_IAP_PORT:-22}"
HOST_KEY_ALIAS="${FAV_BACKUP_HOST_KEY_ALIAS:-}"
IAP_CREDENTIALS_FILE="${FAV_BACKUP_IAP_CREDENTIALS_FILE:-}"
IAP_GCLOUD="${FAV_BACKUP_IAP_GCLOUD:-}"
IAP_PYTHON="${FAV_BACKUP_IAP_PYTHON:-}"
IAP_PROXY_TYPE="${FAV_BACKUP_IAP_PROXY_TYPE:-}"
IAP_PROXY_ADDRESS="${FAV_BACKUP_IAP_PROXY_ADDRESS:-}"
IAP_PROXY_PORT="${FAV_BACKUP_IAP_PROXY_PORT:-}"

TMP_IAP_DIR=""
ACTIVE_RSYNC_PID=""

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
die() { printf '%s fav-backup-pull ERROR: %s\n' "$(stamp)" "$*" >&2; exit 2; }

cleanup_iap_tmp() {
  if [[ -n "${TMP_IAP_DIR}" && -d "${TMP_IAP_DIR}" ]]; then
    rm -rf "${TMP_IAP_DIR}"
  fi
}

handle_signal() {
  if [[ -n "${ACTIVE_RSYNC_PID}" ]]; then
    kill -TERM "${ACTIVE_RSYNC_PID}" 2>/dev/null || true
    wait "${ACTIVE_RSYNC_PID}" 2>/dev/null || true
  fi
  cleanup_iap_tmp
  exit 143
}

trap cleanup_iap_tmp EXIT
trap handle_signal INT TERM

reject_forbidden_target() {
  local label="$1"
  local path="$2"
  [[ -n "${path}" ]] || die "${label} must not be empty"
  case "${path}" in
    /Volumes|/Volumes/*)
      die "${label}: refusing external /Volumes path (launchd must stay on Mini internal disk): ${path}"
      ;;
    /var/www|/var/www/*)
      die "${label}: refusing /var/www path: ${path}"
      ;;
  esac
  if [[ "$(basename -- "${path}")" == "health.json" ]]; then
    die "${label}: refusing to write public health.json: ${path}"
  fi
}

validate_token() {
  local label="$1"
  local val="$2"
  local pattern="$3"
  [[ -n "${val}" ]] || die "${label} must not be empty"
  if [[ "${val}" == *$'\n'* || "${val}" == *$'\r'* ]]; then
    die "${label} must not contain newlines"
  fi
  if [[ ! "${val}" =~ ${pattern} ]]; then
    die "${label} contains invalid characters: ${val}"
  fi
}

resolve_internal_tmp_root() {
  local candidate=""
  if command -v getconf >/dev/null 2>&1; then
    candidate="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || true)"
  fi
  if [[ -n "${candidate}" && -d "${candidate}" ]]; then
    case "${candidate}" in
      /Volumes|/Volumes/*|*[[:space:]]*) candidate="" ;;
    esac
  else
    candidate=""
  fi
  if [[ -z "${candidate}" ]]; then
    candidate="/tmp"
  fi
  printf '%s' "${candidate%/}"
}

resolve_cloudsdk_python() {
  if [[ -n "${IAP_PYTHON}" ]]; then
    if [[ -x "${IAP_PYTHON}" ]] && "${IAP_PYTHON}" -I -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      printf '%s' "${IAP_PYTHON}"
      return 0
    fi
    return 1
  fi
  local name cand
  for name in python3.14 python3.13 python3.12 python3.11 python3; do
    cand="$(command -v "${name}" 2>/dev/null || true)"
    if [[ -n "${cand}" && -x "${cand}" ]]; then
      if "${cand}" -I -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
        printf '%s' "${cand}"
        return 0
      fi
    fi
  done
  return 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --skip-rsync) SKIP_RSYNC=1; shift ;;
    --stage) [[ $# -ge 2 ]] || die "missing value for --stage"; STAGE="$2"; STAGE_EXPLICIT=1; shift 2 ;;
    --state-file) [[ $# -ge 2 ]] || die "missing value for --state-file"; STATE_FILE="$2"; STATE_FILE_EXPLICIT=1; shift 2 ;;
    --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON="$2"; shift 2 ;;
    --remote) [[ $# -ge 2 ]] || die "missing value for --remote"; REMOTE="$2"; shift 2 ;;
    --key) [[ $# -ge 2 ]] || die "missing value for --key"; KEY="$2"; shift 2 ;;
    --known-hosts) [[ $# -ge 2 ]] || die "missing value for --known-hosts"; KNOWN_HOSTS="$2"; shift 2 ;;
    --iap-instance) [[ $# -ge 2 ]] || die "missing value for --iap-instance"; IAP_INSTANCE="$2"; shift 2 ;;
    --iap-zone) [[ $# -ge 2 ]] || die "missing value for --iap-zone"; IAP_ZONE="$2"; shift 2 ;;
    --iap-project) [[ $# -ge 2 ]] || die "missing value for --iap-project"; IAP_PROJECT="$2"; shift 2 ;;
    --iap-port) [[ $# -ge 2 ]] || die "missing value for --iap-port"; IAP_PORT="$2"; shift 2 ;;
    --host-key-alias) [[ $# -ge 2 ]] || die "missing value for --host-key-alias"; HOST_KEY_ALIAS="$2"; shift 2 ;;
    --iap-credentials-file) [[ $# -ge 2 ]] || die "missing value for --iap-credentials-file"; IAP_CREDENTIALS_FILE="$2"; shift 2 ;;
    --iap-gcloud) [[ $# -ge 2 ]] || die "missing value for --iap-gcloud"; IAP_GCLOUD="$2"; shift 2 ;;
    --iap-python) [[ $# -ge 2 ]] || die "missing value for --iap-python"; IAP_PYTHON="$2"; shift 2 ;;
    --iap-proxy-type) [[ $# -ge 2 ]] || die "missing value for --iap-proxy-type"; IAP_PROXY_TYPE="$2"; shift 2 ;;
    --iap-proxy-address) [[ $# -ge 2 ]] || die "missing value for --iap-proxy-address"; IAP_PROXY_ADDRESS="$2"; shift 2 ;;
    --iap-proxy-port) [[ $# -ge 2 ]] || die "missing value for --iap-proxy-port"; IAP_PROXY_PORT="$2"; shift 2 ;;
    -h|--help)
      printf 'Usage: %s [--dry-run] [--skip-rsync] [--stage DIR] [--state-file PATH] [--remote USER@HOST] [--key PATH] [--known-hosts PATH] [--iap-instance NAME --iap-zone ZONE --iap-project PROJ --host-key-alias ALIAS --iap-credentials-file PATH ...]\n' "$0"
      exit 0
      ;;
    *) die "unknown option: $1" ;;
  esac
done

reject_forbidden_target "stage" "${STAGE}"
reject_forbidden_target "state-file" "${STATE_FILE}"

[[ -x "${PYTHON}" ]] || die "python not executable: ${PYTHON}"
[[ -f "${CHECK_SCRIPT}" ]] || die "missing check script: ${CHECK_SCRIPT}"
[[ ! -L "${STAGE}" ]] || die "stage must not be a symlink: ${STAGE}"
[[ ! -L "${STATE_FILE}" ]] || die "state-file must not be a symlink: ${STATE_FILE}"

IAP_MODE=0
if [[ -n "${IAP_INSTANCE}${IAP_ZONE}${IAP_PROJECT}${HOST_KEY_ALIAS}${IAP_CREDENTIALS_FILE}${IAP_GCLOUD}${IAP_PYTHON}${IAP_PROXY_TYPE}${IAP_PROXY_ADDRESS}${IAP_PROXY_PORT}" ]]; then
  IAP_MODE=1
fi

if [[ "${IAP_MODE}" == "1" ]]; then
  # Enforce isolated stage and state paths so IAP/usw1 pulls NEVER evict same-day DO backups
  # or overwrite the legacy DO ops status file.
  if [[ "${STAGE_EXPLICIT}" != "1" || "${STATE_FILE_EXPLICIT}" != "1" ]]; then
    die "IAP mode requires explicit non-default --stage and --state-file"
  fi
  if ! "${PYTHON}" -I -c '
import os, sys
st, def_st, sf, def_sf = [os.path.realpath(p) for p in sys.argv[1:5]]
if st == def_st or sf == def_sf:
    raise SystemExit(1)
' "${STAGE}" "${DEFAULT_STAGE}" "${STATE_FILE}" "${DEFAULT_STATE_FILE}"; then
    die "IAP mode refuses default DO stage/state paths (${DEFAULT_STAGE} / ${DEFAULT_STATE_FILE})"
  fi

  validate_token "iap-instance" "${IAP_INSTANCE}" '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'
  validate_token "iap-zone" "${IAP_ZONE}" '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'
  validate_token "iap-project" "${IAP_PROJECT}" '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'
  validate_token "host-key-alias" "${HOST_KEY_ALIAS}" '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'
  validate_token "remote" "${REMOTE}" '^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$'
  validate_token "iap-port" "${IAP_PORT}" '^[0-9]{1,5}$'
  if [[ "${IAP_PORT}" -lt 1 || "${IAP_PORT}" -gt 65535 ]]; then
    die "iap-port out of range (1..65535): ${IAP_PORT}"
  fi
  [[ -n "${IAP_CREDENTIALS_FILE}" ]] || die "IAP mode requires --iap-credentials-file <0600 JSON>"
  case "${KEY}" in
    *[[:space:]]*|*[\'\"]*) die "IAP mode: --key path must not contain whitespace or quotes: ${KEY}" ;;
  esac
  case "${KNOWN_HOSTS}" in
    *[[:space:]]*|*[\'\"]*) die "IAP mode: --known-hosts path must not contain whitespace or quotes: ${KNOWN_HOSTS}" ;;
  esac

  if [[ -n "${IAP_PROXY_TYPE}${IAP_PROXY_ADDRESS}${IAP_PROXY_PORT}" ]]; then
    case "${IAP_PROXY_TYPE}" in
      http|http_no_tunnel|socks4|socks5) ;;
      *) die "invalid --iap-proxy-type (expected http|http_no_tunnel|socks4|socks5): ${IAP_PROXY_TYPE}" ;;
    esac
    validate_token "iap-proxy-address" "${IAP_PROXY_ADDRESS}" '^[A-Za-z0-9._:-]{1,253}$'
    validate_token "iap-proxy-port" "${IAP_PROXY_PORT}" '^[0-9]{1,5}$'
    if [[ "${IAP_PROXY_PORT}" -lt 1 || "${IAP_PROXY_PORT}" -gt 65535 ]]; then
      die "iap-proxy-port out of range (1..65535): ${IAP_PROXY_PORT}"
    fi
  fi
fi

mkdir -p -m 0700 "${STAGE}"
mkdir -p -m 0700 "$(dirname -- "${STATE_FILE}")"

rsync_rc=0
if [[ "${SKIP_RSYNC}" == "0" ]]; then
  if [[ ! -r "${KEY}" ]]; then
    # N2: treat unreadable SSH key as an rsync failure and still run fav_backup_check.py
    # so the private ops state file records healthy=false instead of staying stale green.
    printf '%s fav-backup-pull WARN: SSH key not readable: %s (running check to record failure)\n' "$(stamp)" "${KEY}" >&2
    rsync_rc=255
  else
    ssh_cmd=""
    if [[ "${IAP_MODE}" == "1" ]]; then
      iap_ready=1
      if ! "${PYTHON}" -I - "${IAP_CREDENTIALS_FILE}" <<'PY' >/dev/null 2>&1; then
import os, stat, sys
p = sys.argv[1]
st = os.lstat(p)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
    raise SystemExit(1)
if stat.S_IMODE(st.st_mode) != 0o600:
    raise SystemExit(2)
if st.st_uid != os.geteuid():
    raise SystemExit(3)
if not os.access(p, os.R_OK):
    raise SystemExit(4)
PY
        printf '%s fav-backup-pull WARN: IAP credentials file missing, symlinked, unreadable, or mode != 0600: %s (running check to record failure)\n' "$(stamp)" "${IAP_CREDENTIALS_FILE}" >&2
        iap_ready=0
      fi

      gcloud_bin=""
      if [[ "${iap_ready}" == "1" ]]; then
        if [[ -n "${IAP_GCLOUD}" ]]; then
          gcloud_bin="${IAP_GCLOUD}"
        else
          gcloud_bin="$(command -v gcloud 2>/dev/null || true)"
        fi
        if [[ -z "${gcloud_bin}" || ! -x "${gcloud_bin}" ]]; then
          printf '%s fav-backup-pull WARN: gcloud executable not found: %s (running check to record failure)\n' "$(stamp)" "${gcloud_bin:-<unset>}" >&2
          iap_ready=0
        fi
      fi

      cloudsdk_py=""
      if [[ "${iap_ready}" == "1" ]]; then
        if ! cloudsdk_py="$(resolve_cloudsdk_python)"; then
          printf '%s fav-backup-pull WARN: Python >= 3.11 for CLOUDSDK_PYTHON not found (running check to record failure)\n' "$(stamp)" >&2
          iap_ready=0
        fi
      fi

      if [[ "${iap_ready}" == "0" ]]; then
        rsync_rc=255
      else
        tmp_root="$(resolve_internal_tmp_root)"
        set +e
        TMP_IAP_DIR="$(mktemp -d "${tmp_root}/.fav-iap.XXXXXX" 2>/dev/null)"
        mk_rc=$?
        set -e
        if [[ "${mk_rc}" -ne 0 || -z "${TMP_IAP_DIR}" || ! -d "${TMP_IAP_DIR}" ]]; then
          printf '%s fav-backup-pull WARN: failed to create ephemeral IAP temp dir under %s (running check to record failure)\n' "$(stamp)" "${tmp_root}" >&2
          TMP_IAP_DIR=""
          rsync_rc=255
        else
        chmod 0700 "${TMP_IAP_DIR}"
        mkdir -p -m 0700 "${TMP_IAP_DIR}/gcloud-config" "${TMP_IAP_DIR}/home"
        proxy_wrapper="${TMP_IAP_DIR}/iap-proxy.sh"
        "${PYTHON}" -I - "${proxy_wrapper}" "${TMP_IAP_DIR}" "${IAP_CREDENTIALS_FILE}" "${cloudsdk_py}" "${gcloud_bin}" "${IAP_INSTANCE}" "${IAP_PORT}" "${IAP_PROJECT}" "${IAP_ZONE}" "${IAP_PROXY_TYPE}" "${IAP_PROXY_ADDRESS}" "${IAP_PROXY_PORT}" <<'PY'
import os, pathlib, shlex, sys

(
    wrapper_path,
    tmp_dir,
    creds_file,
    py_bin,
    gcloud_bin,
    instance,
    port,
    project,
    zone,
    proxy_type,
    proxy_addr,
    proxy_port,
) = sys.argv[1:13]

env_pairs = [
    'PATH=/usr/bin:/bin',
    f'HOME={tmp_dir}/home',
    f'TMPDIR={tmp_dir}',
    f'CLOUDSDK_CONFIG={tmp_dir}/gcloud-config',
    f'CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE={creds_file}',
    f'CLOUDSDK_PYTHON={py_bin}',
    'CLOUDSDK_CORE_DISABLE_PROMPTS=1',
]
if proxy_type and proxy_addr and proxy_port:
    env_pairs.extend([
        f'CLOUDSDK_PROXY_TYPE={proxy_type}',
        f'CLOUDSDK_PROXY_ADDRESS={proxy_addr}',
        f'CLOUDSDK_PROXY_PORT={proxy_port}',
    ])

cmd = [
    '/usr/bin/env', '-i',
    *env_pairs,
    gcloud_bin,
    'compute', 'start-iap-tunnel',
    instance, port,
    f'--project={project}',
    f'--zone={zone}',
    '--listen-on-stdin',
    '--verbosity=error',
]
lines = [
    '#!/bin/sh',
    'exec ' + ' '.join(shlex.quote(tok) for tok in cmd),
    '',
]
p = pathlib.Path(wrapper_path)
p.write_text('\n'.join(lines), encoding='utf-8')
os.chmod(p, 0o700)
PY
        ssh_cmd="${SSH_BIN} -F none -i ${KEY} -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=${HOST_KEY_ALIAS} -o UserKnownHostsFile=${KNOWN_HOSTS} -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ProxyCommand=${proxy_wrapper}"
        fi
      fi
    else
      ssh_cmd="${SSH_BIN} -F none -i ${KEY} -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${KNOWN_HOSTS} -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4"
    fi

    if [[ -n "${ssh_cmd}" ]]; then
      rsync_flags=(-rt --timeout=120 --max-size=600m)
      if [[ "${DRY_RUN}" == "1" ]]; then
        rsync_flags+=(-n -v)
      fi
      set +e
      "${RSYNC_BIN}" "${rsync_flags[@]}" \
        --exclude='.*' \
        --include='status.json' \
        --include='fav-*.sqlite3.age' \
        --include='fav-*.sqlite3.age.sha256' \
        --exclude='*' \
        -e "${ssh_cmd}" \
        "${REMOTE}:./" "${STAGE}/" &
      ACTIVE_RSYNC_PID=$!
      wait "${ACTIVE_RSYNC_PID}"
      rsync_rc=$?
      ACTIVE_RSYNC_PID=""
      set -e
      if [[ "${rsync_rc}" -ne 0 ]]; then
        printf '%s fav-backup-pull WARN: rsync exited %s (running check on staged files)\n' "$(stamp)" "${rsync_rc}" >&2
      fi
    fi
  fi
fi

check_args=(
  --stage-dir "${STAGE}"
  --state-file "${STATE_FILE}"
  --rsync-exit "${rsync_rc}"
)
if [[ "${DRY_RUN}" == "1" ]]; then
  check_args+=(--dry-run)
fi

set +e
"${PYTHON}" -I -B "${CHECK_SCRIPT}" "${check_args[@]}"
check_rc=$?
set -e

if [[ "${rsync_rc}" -eq 0 && "${check_rc}" -eq 0 ]]; then
  printf '%s fav-backup-pull ok%s\n' "$(stamp)" "$([[ "${DRY_RUN}" == "1" ]] && printf ' (dry-run)' || true)"
  exit 0
fi

printf '%s fav-backup-pull ALERT: rsync_rc=%s check_rc=%s state=%s\n' "$(stamp)" "${rsync_rc}" "${check_rc}" "${STATE_FILE}" >&2
if [[ "${check_rc}" -ne 0 ]]; then
  exit "${check_rc}"
fi
exit "${rsync_rc}"
