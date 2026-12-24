#!/usr/bin/env bash
# Idempotent setup and rollback for the Shiguang single-user favorites vault on DO (item:925 L3).
#
# Target locked baseline (docs/fav-contract.md §0 & §1.1):
#   - Ubuntu 22.04.5 LTS / Python 3.10.12 / SQLite 3.37.2 / nginx 1.18.0 (www-data:www-data)
#   - Users:
#       sgfav     (system user, nologin, SupplementaryGroups=www-data)
#       sgfav-ro  (system user, /bin/sh forced-command rrsync -ro /srv/shiguang-fav/backups)
#   - Layout:
#       /opt/shiguang-fav/releases   root:root        0755
#       /srv/shiguang-fav            sgfav:sgfav-ro   0750
#       /srv/shiguang-fav/db         sgfav:sgfav      0700
#       /srv/shiguang-fav/auth       sgfav:sgfav      0700
#       /srv/shiguang-fav/backups    sgfav:sgfav-ro   2750
#       /etc/shiguang-fav            root:sgfav       0750 (holds backup-recipient.pub 0640; NEVER private key)
#
# Usage:
#   deploy/fav-do-setup.sh install --reader-key MINI_RO.pub [--age-recipient-file PUB.txt] [--check-only|--dry-run]
#   deploy/fav-do-setup.sh --check-only [--reader-key MINI_RO.pub] [--age-recipient-file PUB.txt]
#   deploy/fav-do-setup.sh rollback [--dry-run]
set -euo pipefail
umask 022

OPT_DIR=/opt/shiguang-fav
SRV_DIR=/srv/shiguang-fav
ETC_DIR=/etc/shiguang-fav
RO_HOME=/var/lib/sgfav-ro
SYSTEMD_DIR=/etc/systemd/system
RRSYNC_BIN=/usr/bin/rrsync
PYTHON_BIN=/usr/bin/python3
AGE_BIN=age
STATIC_RESERVE_MIB=2560
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 2
}

info() {
  printf '[fav-do-setup] %s\n' "$*"
}

usage() {
  cat <<'EOF'
Usage:
  fav-do-setup.sh install --reader-key <ED25519_PUB> [--age-recipient-file <AGE_PUB>] [--skip-systemd] [--check-only|--dry-run]
  fav-do-setup.sh --check-only [--reader-key <ED25519_PUB>] [--age-recipient-file <AGE_PUB>]
  fav-do-setup.sh rollback [--dry-run]

Options:
  --reader-key PATH          Single-line ssh-ed25519 public key for sgfav-ro (rrsync -ro)
  --age-recipient-file PATH  age public recipient file (must contain age1... and NEVER AGE-SECRET-KEY-)
  --opt-dir PATH             Override /opt/shiguang-fav (must NEVER be under /var/www)
  --srv-dir PATH             Override /srv/shiguang-fav (must NEVER be under /var/www)
  --etc-dir PATH             Override /etc/shiguang-fav (must NEVER be under /var/www)
  --ro-home PATH             Override /var/lib/sgfav-ro (must NEVER be under /var/www)
  --python PATH              Python 3.10+ interpreter (default: /usr/bin/python3)
  --skip-systemd             Skip installing systemd unit files
  --check-only, --dry-run    Validate inputs and environment without making any changes
  -h, --help                 Show this help message
EOF
}

reject_var_www_path() {
  local label="$1"
  local raw="$2"
  [[ -n "${raw}" ]] || die "${label}: path must not be empty"
  [[ "${raw}" == /* ]] || die "${label}: must be an absolute path: ${raw}"
  local norm
  norm="$("${PYTHON_BIN}" -I -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${raw}" 2>/dev/null || printf '%s' "${raw}")"
  case "${raw}" in
    /var/www|/var/www/*)
      die "${label}: refusing to place favorites vault files under /var/www: ${raw}"
      ;;
  esac
  case "${norm}" in
    /var/www|/var/www/*|/private/var/www|/private/var/www/*)
      die "${label}: resolved path falls under /var/www: ${norm}"
      ;;
  esac
}

read_ed25519_pubkey() {
  local key_file="$1"
  [[ -f "${key_file}" && ! -L "${key_file}" ]] || die "missing or symlinked key file: ${key_file}"
  local key
  key="$("${PYTHON_BIN}" -I -c '
import sys
from pathlib import Path
raw = Path(sys.argv[1]).read_text(encoding="utf-8")
lines = [ln for ln in raw.splitlines() if ln.strip() != ""]
if len(lines) != 1 or len(raw.splitlines()) != 1:
    raise SystemExit(2)
print(lines[0].strip())
' "${key_file}")" || die "key file must hold exactly one non-empty line: ${key_file}"
  if ! printf '%s\n' "${key}" | grep -Eq '^ssh-ed25519 [A-Za-z0-9+/]{68}( [A-Za-z0-9._@-]+)?$'; then
    die "not a plain single-line ssh-ed25519 public key (options disallowed): ${key_file}"
  fi
  printf '%s' "${key}"
}

validate_age_recipient_file() {
  local pub_file="$1"
  [[ -f "${pub_file}" && ! -L "${pub_file}" ]] || die "missing or symlinked age recipient file: ${pub_file}"
  if grep -q 'AGE-SECRET-KEY-' "${pub_file}"; then
    die "REFUSED: private key detected in ${pub_file}; DO must NEVER store age secret keys"
  fi
  local valid_count=0
  local line trimmed
  while IFS= read -r line || [[ -n "${line}" ]]; do
    trimmed="$(printf '%s' "${line}" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    [[ -z "${trimmed}" || "${trimmed}" == \#* ]] && continue
    if ! printf '%s\n' "${trimmed}" | grep -Eq '^age1[0-9a-z]{58}$'; then
      die "invalid age public recipient line in ${pub_file}"
    fi
    valid_count=$((valid_count + 1))
  done < "${pub_file}"
  [[ "${valid_count}" -ge 1 ]] || die "no age1... recipient found in ${pub_file}"
}

run_precheck() {
  local reader_key_file="$1"
  local age_pub_file="$2"
  local check_only="$3"
  local missing=0

  reject_var_www_path "opt-dir" "${OPT_DIR}"
  reject_var_www_path "srv-dir" "${SRV_DIR}"
  reject_var_www_path "etc-dir" "${ETC_DIR}"
  reject_var_www_path "ro-home" "${RO_HOME}"

  if [[ -n "${reader_key_file}" ]]; then
    read_ed25519_pubkey "${reader_key_file}" >/dev/null
    info "PASS: reader SSH public key validated (${reader_key_file})"
  elif [[ "${check_only}" == "1" ]]; then
    info "WARN: --reader-key not supplied (required for live install)"
  else
    die "missing required --reader-key <ED25519_PUB>"
  fi

  if [[ -n "${age_pub_file}" ]]; then
    validate_age_recipient_file "${age_pub_file}"
    info "PASS: age public recipient file validated (${age_pub_file})"
  else
    info "NOTE: --age-recipient-file not supplied (install public key to ${ETC_DIR}/backup-recipient.pub before enabling backup timer)"
  fi

  if command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
    local py_ver
    py_ver="$("${PYTHON_BIN}" -I -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')"
    if "${PYTHON_BIN}" -I -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
      info "PASS: python runtime ${py_ver} (>= 3.10)"
    else
      info "FAIL: python runtime ${py_ver} (< 3.10)"
      missing=1
    fi
  else
    info "FAIL: python binary not found: ${PYTHON_BIN}"
    missing=1
  fi

  if [[ -x "${RRSYNC_BIN}" ]]; then
    info "PASS: rrsync present (${RRSYNC_BIN})"
  else
    info "WARN: rrsync not found at ${RRSYNC_BIN} (required on DO for sgfav-ro)"
    [[ "${check_only}" == "1" ]] || missing=1
  fi

  if command -v "${AGE_BIN}" >/dev/null 2>&1; then
    info "PASS: age binary present ($(command -v "${AGE_BIN}"))"
  else
    info "WARN: age binary not found (install Ubuntu package age 1.0.0-1ubuntu0.1 per A5 checklist)"
  fi

  if [[ "${check_only}" == "0" && "$(id -u)" -ne 0 ]]; then
    die "install/rollback must be run as root (or pass --check-only / --dry-run)"
  fi

  if [[ "${check_only}" == "0" ]]; then
    if ! getent group www-data >/dev/null 2>&1; then
      die "group www-data does not exist (expected nginx worker group on Ubuntu)"
    fi
    local free_mib
    free_mib="$("${PYTHON_BIN}" -I -c 'import os,sys; s=os.statvfs(sys.argv[1]); print((s.f_bavail*s.f_frsize)//(1024*1024))' "$(dirname "${SRV_DIR}")")"
    if [[ "${free_mib}" -lt "${STATIC_RESERVE_MIB}" ]]; then
      die "insufficient disk space on $(dirname "${SRV_DIR}"): ${free_mib} MiB < ${STATIC_RESERVE_MIB} MiB static reserve"
    fi
    info "PASS: free disk ${free_mib} MiB >= ${STATIC_RESERVE_MIB} MiB"
  fi

  [[ "${missing}" -eq 0 ]] || die "precheck failed with missing prerequisites"
}

ensure_sgfav_user() {
  if ! getent passwd sgfav >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin sgfav
  fi
  usermod -p '*' --shell /usr/sbin/nologin sgfav
  usermod -aG www-data sgfav
}

ensure_sgfav_ro_user() {
  if ! getent passwd sgfav-ro >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "${RO_HOME}" --no-create-home --shell /bin/sh sgfav-ro
  fi
  usermod -p '*' --shell /bin/sh sgfav-ro
  install -d -o root -g root -m 0755 "${RO_HOME}" "${RO_HOME}/.ssh"
}

write_ro_authorized_keys() {
  local key="$1"
  local forced_cmd="${RRSYNC_BIN} -ro ${SRV_DIR}/backups"
  local tmp
  tmp="$(mktemp "${RO_HOME}/.ssh/.authorized_keys.XXXXXX")"
  printf 'restrict,command="%s" %s\n' "${forced_cmd}" "${key}" > "${tmp}"
  chown root:root "${tmp}"
  chmod 0644 "${tmp}"
  mv -f "${tmp}" "${RO_HOME}/.ssh/authorized_keys"
}

install_systemd_units() {
  local unit
  for unit in shiguang-fav.service shiguang-fav-backup.service shiguang-fav-backup.timer; do
    [[ -f "${HERE}/${unit}" ]] || die "missing unit file next to setup script: ${HERE}/${unit}"
    install -o root -g root -m 0644 "${HERE}/${unit}" "${SYSTEMD_DIR}/${unit}"
  done
  if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload
  fi
}

cmd_install() {
  local reader_key_file=""
  local age_pub_file=""
  local check_only=0
  local skip_systemd=0

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --reader-key) [[ $# -ge 2 ]] || die "missing value for --reader-key"; reader_key_file="$2"; shift 2 ;;
      --age-recipient-file) [[ $# -ge 2 ]] || die "missing value for --age-recipient-file"; age_pub_file="$2"; shift 2 ;;
      --opt-dir) [[ $# -ge 2 ]] || die "missing value for --opt-dir"; OPT_DIR="$2"; shift 2 ;;
      --srv-dir) [[ $# -ge 2 ]] || die "missing value for --srv-dir"; SRV_DIR="$2"; shift 2 ;;
      --etc-dir) [[ $# -ge 2 ]] || die "missing value for --etc-dir"; ETC_DIR="$2"; shift 2 ;;
      --ro-home) [[ $# -ge 2 ]] || die "missing value for --ro-home"; RO_HOME="$2"; shift 2 ;;
      --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON_BIN="$2"; shift 2 ;;
      --skip-systemd) skip_systemd=1; shift ;;
      --check-only|--dry-run) check_only=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  run_precheck "${reader_key_file}" "${age_pub_file}" "${check_only}"

  if [[ "${check_only}" == "1" ]]; then
    info "DRY-RUN/CHECK-ONLY complete. Planned layout:"
    info "  users: sgfav (nologin, SupplementaryGroups=www-data), sgfav-ro (rrsync -ro ${SRV_DIR}/backups)"
    info "  dirs:  ${OPT_DIR}/releases (root:root 0755)"
    info "         ${SRV_DIR} (sgfav:sgfav-ro 0750)"
    info "         ${SRV_DIR}/db (sgfav:sgfav 0700)"
    info "         ${SRV_DIR}/auth (sgfav:sgfav 0700)"
    info "         ${SRV_DIR}/backups (sgfav:sgfav-ro 2750)"
    info "         ${ETC_DIR} (root:sgfav 0750)"
    return 0
  fi

  local reader_key
  reader_key="$(read_ed25519_pubkey "${reader_key_file}")"

  ensure_sgfav_user
  ensure_sgfav_ro_user

  install -d -o root -g root -m 0755 "${OPT_DIR}" "${OPT_DIR}/releases"
  install -d -o sgfav -g sgfav-ro -m 0750 "${SRV_DIR}"
  install -d -o sgfav -g sgfav -m 0700 "${SRV_DIR}/db" "${SRV_DIR}/auth"
  install -d -o sgfav -g sgfav-ro -m 2750 "${SRV_DIR}/backups"
  install -d -o root -g sgfav -m 0750 "${ETC_DIR}"

  if [[ -n "${age_pub_file}" ]]; then
    install -o root -g sgfav -m 0640 "${age_pub_file}" "${ETC_DIR}/backup-recipient.pub"
  fi

  write_ro_authorized_keys "${reader_key}"

  if [[ "${skip_systemd}" == "0" ]]; then
    install_systemd_units
  fi

  info "installed: opt=${OPT_DIR} srv=${SRV_DIR} ro_home=${RO_HOME} systemd=$((1 - skip_systemd))"
}

cmd_rollback() {
  local dry_run=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --ro-home) [[ $# -ge 2 ]] || die "missing value for --ro-home"; RO_HOME="$2"; shift 2 ;;
      --dry-run|--check-only) dry_run=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  reject_var_www_path "ro-home" "${RO_HOME}"
  if [[ "${dry_run}" == "1" ]]; then
    info "DRY-RUN rollback: would stop/disable shiguang-fav-backup.timer and shiguang-fav.service, clear ${RO_HOME}/.ssh/authorized_keys, and KEEP all data under ${SRV_DIR}"
    return 0
  fi

  [[ "$(id -u)" -eq 0 ]] || die "rollback must be run as root"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl disable --now shiguang-fav-backup.timer shiguang-fav.service 2>/dev/null || true
  fi
  if [[ -f "${RO_HOME}/.ssh/authorized_keys" ]]; then
    : > "${RO_HOME}/.ssh/authorized_keys"
  fi
  info "rolled back: services stopped/disabled and sgfav-ro key cleared; DB and backups under ${SRV_DIR} preserved"
}

main() {
  if [[ $# -eq 0 ]]; then
    usage >&2
    exit 2
  fi
  case "$1" in
    install) shift; cmd_install "$@" ;;
    rollback) shift; cmd_rollback "$@" ;;
    --check-only|--dry-run) cmd_install "$@" ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown command: $1 (expected install, rollback, or --check-only)" ;;
  esac
}

main "$@"
