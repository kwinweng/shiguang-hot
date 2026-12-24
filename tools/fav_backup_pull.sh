#!/usr/bin/env bash
# Pull encrypted favorites backups and status.json from DO (sgfav-ro via rrsync -ro)
# onto the Mac mini internal disk, verify SHA-256, rotate 7d+4w retention, and check alerts.
#
# Item:925 M7/M8 hard rules:
#   - NEVER writes to external disk /Volumes/kwin_SSD (launchd TCC rule).
#   - NEVER writes to public data/health.json (alerts go to private ops state file only).
#
# Usage:
#   fav_backup_pull.sh [--dry-run] [--skip-rsync] [--stage DIR] [--state-file PATH] [--remote USER@HOST] [--key PATH]
set -euo pipefail
umask 077

BASE="${HOME}/projects/shiguang-news-publish"
STAGE="${FAV_BACKUP_STAGE:-${BASE}/fav-backup-stage}"
STATE_FILE="${FAV_BACKUP_STATE_FILE:-${BASE}/state/fav-backup-ops-status.json}"
PYTHON="${FAV_BACKUP_PYTHON:-/usr/bin/python3}"
CHECK_SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/fav_backup_check.py"
KEY="${FAV_BACKUP_KEY:-${HOME}/.ssh/shiguang_fav_ro_do}"
REMOTE="${FAV_BACKUP_REMOTE:-sgfav-ro@159.65.11.18}"
DRY_RUN=0
SKIP_RSYNC=0

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
die() { printf '%s fav-backup-pull ERROR: %s\n' "$(stamp)" "$*" >&2; exit 2; }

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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --skip-rsync) SKIP_RSYNC=1; shift ;;
    --stage) [[ $# -ge 2 ]] || die "missing value for --stage"; STAGE="$2"; shift 2 ;;
    --state-file) [[ $# -ge 2 ]] || die "missing value for --state-file"; STATE_FILE="$2"; shift 2 ;;
    --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON="$2"; shift 2 ;;
    --remote) [[ $# -ge 2 ]] || die "missing value for --remote"; REMOTE="$2"; shift 2 ;;
    --key) [[ $# -ge 2 ]] || die "missing value for --key"; KEY="$2"; shift 2 ;;
    -h|--help)
      printf 'Usage: %s [--dry-run] [--skip-rsync] [--stage DIR] [--state-file PATH] [--remote USER@HOST] [--key PATH]\n' "$0"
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
    rsync_flags=(-rt --timeout=120 --max-size=600m)
    if [[ "${DRY_RUN}" == "1" ]]; then
      rsync_flags+=(-n -v)
    fi
    ssh_cmd="/usr/bin/ssh -F none -i ${KEY} -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${HOME}/.ssh/known_hosts -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4"
    set +e
    /usr/bin/rsync "${rsync_flags[@]}" \
      --exclude='.*' \
      --include='status.json' \
      --include='fav-*.sqlite3.age' \
      --include='fav-*.sqlite3.age.sha256' \
      --exclude='*' \
      -e "${ssh_cmd}" \
      "${REMOTE}:./" "${STAGE}/"
    rsync_rc=$?
    set -e
    if [[ "${rsync_rc}" -ne 0 ]]; then
      printf '%s fav-backup-pull WARN: rsync exited %s (running check on staged files)\n' "$(stamp)" "${rsync_rc}" >&2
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
