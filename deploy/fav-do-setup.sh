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
APP_USER=sgfav
SYNC_USER=""
BACKUPS_DIR=""
PUBLIC_PARENT=""
SYSTEMD_DIR=/etc/systemd/system
TMPFILES_DIR=/etc/tmpfiles.d
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMD_SRC_DIR="${HERE}"
SYSTEMD_SRC_DIR_EXPLICIT=0
TMPFILES_CONF=""
INSTALL_NEWS_SYNC=0
RRSYNC_BIN=/usr/bin/rrsync
PYTHON_BIN=/usr/bin/python3
AGE_BIN=age
STATIC_RESERVE_MIB=2560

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
  fav-do-setup.sh install --reader-key <ED25519_PUB> [--age-recipient-file <AGE_PUB>] [options]
  fav-do-setup.sh --check-only [--reader-key <ED25519_PUB>] [--age-recipient-file <AGE_PUB>] [options]
  fav-do-setup.sh rollback [--ro-home PATH] [--srv-dir PATH] [--backups-dir PATH] [--app-user USER] [--dry-run]

Options:
  --reader-key PATH          Single-line ssh-ed25519 public key for sgfav-ro (rrsync -ro)
  --age-recipient-file PATH  age public recipient file (must contain age1... and NEVER AGE-SECRET-KEY-)
  --opt-dir PATH             Override /opt/shiguang-fav (must NEVER be under /var/www)
  --srv-dir PATH             Override /srv/shiguang-fav (must NEVER be under /var/www)
  --etc-dir PATH             Override /etc/shiguang-fav (must NEVER be under /var/www)
  --ro-home PATH             Override /var/lib/sgfav-ro (must NEVER be under /var/www)
  --app-user USER            App service system user (default: sgfav; e.g. sg-hot on usw1)
  --sync-user USER           Optional dedicated public-site sync user (e.g. sg-hot-sync on usw1)
  --backups-dir PATH         Override backup directory (default: <srv-dir>/backups; e.g. /var/lib/shiguang-backups/hot)
  --public-parent PATH       Optional public static parent dir (e.g. /var/www/news-public on usw1)
  --systemd-src-dir PATH     Directory containing systemd unit templates (default: deploy/)
  --tmpfiles-conf PATH       Optional systemd tmpfiles.d config to install and apply before units
  --install-news-sync        Also install news-sync.service and news-sync.timer from --systemd-src-dir
  --python PATH              Python 3.10+ interpreter (default: /usr/bin/python3)
  --skip-systemd             Skip installing systemd unit files
  --check-only, --dry-run    Validate inputs and environment without making any changes
  -h, --help                 Show this help message
EOF
}

validate_unix_user() {
  local label="$1"
  local user="$2"
  [[ -n "${user}" ]] || die "${label}: username must not be empty"
  if [[ "${user}" == *$'\n'* || "${user}" == *$'\r'* ]]; then
    die "${label}: username must not contain newlines"
  fi
  if [[ ! "${user}" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
    die "${label}: invalid POSIX system username: ${user}"
  fi
  if [[ "${user}" == "root" || "${user}" == "sgfav-ro" ]]; then
    die "${label}: refusing reserved user '${user}' as service user"
  fi
}

validate_safe_abs_path() {
  local label="$1"
  local raw="$2"
  [[ -n "${raw}" ]] || die "${label}: path must not be empty"
  if [[ "${raw}" == *$'\n'* || "${raw}" == *$'\r'* ]]; then
    die "${label}: path must not contain newlines"
  fi
  [[ "${raw}" == /* ]] || die "${label}: must be an absolute path: ${raw}"
  if [[ ! "${raw}" =~ ^[A-Za-z0-9_./-]+$ ]]; then
    die "${label}: path contains forbidden characters (spaces/quotes/shell metachars disallowed): ${raw}"
  fi
  case "/${raw}/" in
    */../*)
      die "${label}: path traversal '..' is disallowed: ${raw}"
      ;;
  esac
}

reject_var_www_path() {
  local label="$1"
  local raw="$2"
  validate_safe_abs_path "${label}" "${raw}"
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

is_external_backups_dir() {
  local eff="${BACKUPS_DIR:-${SRV_DIR}/backups}"
  "${PYTHON_BIN}" -I -c '
import os, sys
srv = os.path.realpath(sys.argv[1]).rstrip("/")
bak = os.path.realpath(sys.argv[2]).rstrip("/")
inside = (bak == srv) or bak.startswith(srv + "/")
raise SystemExit(1 if inside else 0)
' "${SRV_DIR}" "${eff}"
}

paths_equal() {
  "${PYTHON_BIN}" -I -c '
import os, sys
raise SystemExit(0 if os.path.realpath(sys.argv[1]).rstrip("/") == os.path.realpath(sys.argv[2]).rstrip("/") else 1)
' "$1" "$2"
}

validate_layout_paths() {
  local eff_bak="${BACKUPS_DIR:-${SRV_DIR}/backups}"

  validate_unix_user "app-user" "${APP_USER}"
  if [[ -n "${SYNC_USER}" ]]; then
    validate_unix_user "sync-user" "${SYNC_USER}"
    if [[ "${SYNC_USER}" == "${APP_USER}" || "${SYNC_USER}" == "sgfav-ro" ]]; then
      die "sync-user (${SYNC_USER}) must be distinct from app-user (${APP_USER}) and sgfav-ro"
    fi
  fi

  reject_var_www_path "opt-dir" "${OPT_DIR}"
  reject_var_www_path "srv-dir" "${SRV_DIR}"
  reject_var_www_path "etc-dir" "${ETC_DIR}"
  reject_var_www_path "ro-home" "${RO_HOME}"
  reject_var_www_path "backups-dir" "${eff_bak}"

  # Ensure backups-dir never collides with /, db, auth, releases, or container roots.
  "${PYTHON_BIN}" -I - "${OPT_DIR}" "${SRV_DIR}" "${ETC_DIR}" "${RO_HOME}" "${eff_bak}" <<'PY' || die "backups-dir (${eff_bak}) collides with forbidden vault path"
import os, sys
opt_d, srv_d, etc_d, ro_d, bak_d = [os.path.realpath(p).rstrip('/') or '/' for p in sys.argv[1:6]]
if bak_d in ('/', opt_d, srv_d, etc_d, ro_d):
    raise SystemExit(1)
forbidden_prefixes = [
    srv_d + '/db',
    srv_d + '/auth',
    srv_d + '/releases',
    opt_d + '/releases',
    etc_d,
    ro_d,
]
for fp in forbidden_prefixes:
    if bak_d == fp or bak_d.startswith(fp + '/'):
        raise SystemExit(1)
PY

  if paths_equal "${OPT_DIR}" "${SRV_DIR}" && ! is_external_backups_dir; then
    die "when --opt-dir equals --srv-dir (${SRV_DIR}), an external --backups-dir outside --srv-dir is required so sgfav-ro never gains traverse access to app root"
  fi

  if [[ -n "${PUBLIC_PARENT}" ]]; then
    validate_safe_abs_path "public-parent" "${PUBLIC_PARENT}"
    "${PYTHON_BIN}" -I - "${PUBLIC_PARENT}" "${OPT_DIR}" "${SRV_DIR}" "${ETC_DIR}" "${RO_HOME}" "${eff_bak}" <<'PY' || die "public-parent (${PUBLIC_PARENT}) overlaps private vault directories"
import os, sys
pub = os.path.realpath(sys.argv[1]).rstrip('/') or '/'
if pub in ('/', '/var', '/var/www', '/private/var/www'):
    raise SystemExit(1)
for priv_raw in sys.argv[2:]:
    priv = os.path.realpath(priv_raw).rstrip('/') or '/'
    if pub == priv or pub.startswith(priv + '/') or priv.startswith(pub + '/'):
        raise SystemExit(1)
PY
  fi
}

parse_tmpfiles_runtime_dir() {
  local conf="$1"
  [[ -f "${conf}" && ! -L "${conf}" ]] || die "missing or symlinked --tmpfiles-conf: ${conf}"
  "${PYTHON_BIN}" -I - "${conf}" "${APP_USER}" <<'PY' || die "invalid --tmpfiles-conf (${conf}): expected 'd /run/<name> 0750 ${APP_USER} www-data -'"
import pathlib, re, sys
conf_path = pathlib.Path(sys.argv[1])
app_user = sys.argv[2]
found = []
for raw in conf_path.read_text(encoding='utf-8').splitlines():
    line = raw.strip()
    if not line or line.startswith('#'):
        continue
    m = re.fullmatch(r'd\s+(/run/[A-Za-z0-9._-]+)\s+0750\s+([a-z_][a-z0-9_-]{0,31})\s+www-data\s+-', line)
    if not m:
        raise SystemExit(1)
    if m.group(2) != app_user:
        raise SystemExit(1)
    found.append(m.group(1))
if len(found) != 1:
    raise SystemExit(1)
print(found[0])
PY
}

validate_systemd_units_and_users() {
  local skip_systemd="$1"
  local check_only="$2"
  local need_check=0
  if [[ "${skip_systemd}" == "0" || "${SYSTEMD_SRC_DIR_EXPLICIT}" == "1" ]]; then
    need_check=1
  fi
  [[ "${need_check}" == "1" ]] || return 0
  [[ -d "${SYSTEMD_SRC_DIR}" ]] || die "systemd source dir not found: ${SYSTEMD_SRC_DIR}"

  local fav_unit="${SYSTEMD_SRC_DIR}/shiguang-fav.service"
  local bk_unit="${SYSTEMD_SRC_DIR}/shiguang-fav-backup.service"
  local bk_timer="${SYSTEMD_SRC_DIR}/shiguang-fav-backup.timer"
  [[ -f "${fav_unit}" ]] || die "missing unit file: ${fav_unit}"
  [[ -f "${bk_unit}" ]] || die "missing unit file: ${bk_unit}"
  [[ -f "${bk_timer}" ]] || die "missing unit file: ${bk_timer}"

  local fav_user bk_user
  fav_user="$(sed -n 's/^User=//p' "${fav_unit}" | head -n 1)"
  bk_user="$(sed -n 's/^User=//p' "${bk_unit}" | head -n 1)"
  [[ "${fav_user}" == "${APP_USER}" ]] || die "app-user (${APP_USER}) does not match User=${fav_user:-<empty>} in ${fav_unit}"
  [[ "${bk_user}" == "${APP_USER}" ]] || die "app-user (${APP_USER}) does not match User=${bk_user:-<empty>} in ${bk_unit}"

  # When SRV_DIR is root:<APP_USER> 0750 (external backups dir / unified slot root) and
  # shiguang-fav.service overrides Group= (e.g. www-data != APP_USER), the unit MUST
  # declare SupplementaryGroups containing APP_USER or the service cannot traverse SRV_DIR.
  if is_external_backups_dir; then
    local fav_group fav_supp
    fav_group="$(sed -n 's/^Group=//p' "${fav_unit}" | head -n 1)"
    fav_supp="$(sed -n 's/^SupplementaryGroups=//p' "${fav_unit}" | tr '\n' ' ')"
    if [[ -n "${fav_group}" && "${fav_group}" != "${APP_USER}" ]]; then
      if [[ " ${fav_supp} " != *" ${APP_USER} "* ]]; then
        die "${fav_unit} sets Group=${fav_group} with root:${APP_USER} 0750 vault root; must declare SupplementaryGroups=${APP_USER}"
      fi
    fi
  fi

  local install_sync=0
  if [[ "${INSTALL_NEWS_SYNC}" == "1" || -n "${SYNC_USER}" ]]; then
    install_sync=1
  fi
  if [[ "${install_sync}" == "1" ]]; then
    local ns_unit="${SYSTEMD_SRC_DIR}/news-sync.service"
    local ns_timer="${SYSTEMD_SRC_DIR}/news-sync.timer"
    [[ -f "${ns_unit}" ]] || die "missing unit file: ${ns_unit}"
    [[ -f "${ns_timer}" ]] || die "missing unit file: ${ns_timer}"
    local ns_user
    ns_user="$(sed -n 's/^User=//p' "${ns_unit}" | head -n 1)"
    if [[ -n "${SYNC_USER}" ]]; then
      [[ "${ns_user}" == "${SYNC_USER}" ]] || die "sync-user (${SYNC_USER}) does not match User=${ns_user:-<empty>} in ${ns_unit}"
    elif [[ -n "${ns_user}" && "${ns_user}" != "root" ]]; then
      die "--install-news-sync with non-root User=${ns_user} in ${ns_unit} requires --sync-user ${ns_user}"
    fi
  fi

  # If any selected unit enforces mandatory InaccessiblePaths=/run/... (without '-' prefix),
  # require --tmpfiles-conf (or pre-existing dir only if not checking a fresh slot template).
  local mandatory_run_dirs
  mandatory_run_dirs="$("${PYTHON_BIN}" -I - "${SYSTEMD_SRC_DIR}" "${install_sync}" <<'PY'
import pathlib, re, sys
src = pathlib.Path(sys.argv[1])
inc_sync = sys.argv[2] == '1'
units = [src / 'shiguang-fav-backup.service']
if inc_sync:
    units.append(src / 'news-sync.service')
found = set()
for u in units:
    if not u.is_file():
        continue
    for raw in u.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if line.startswith('InaccessiblePaths='):
            for tok in line.split('=', 1)[1].split():
                if tok.startswith('/run/'):
                    found.add(tok)
for d in sorted(found):
    print(d)
PY
)"
  if [[ -n "${mandatory_run_dirs}" ]]; then
    if [[ -z "${TMPFILES_CONF}" ]]; then
      die "units under ${SYSTEMD_SRC_DIR} enforce mandatory InaccessiblePaths (${mandatory_run_dirs}); pass --tmpfiles-conf so the runtime dir is created before services start"
    fi
    local tf_dir
    tf_dir="$(parse_tmpfiles_runtime_dir "${TMPFILES_CONF}")"
    local req_dir
    while IFS= read -r req_dir; do
      [[ -z "${req_dir}" ]] && continue
      [[ "${req_dir}" == "${tf_dir}" ]] || die "tmpfiles runtime dir (${tf_dir}) does not match mandatory InaccessiblePaths (${req_dir})"
    done <<< "${mandatory_run_dirs}"
  fi

  # If fav/backup units reference /var/www/news-public, require either --public-parent or existing dir in live install.
  if grep -Eq '(ReadOnlyPaths|InaccessiblePaths)=.*/var/www/news-public' "${fav_unit}" "${bk_unit}"; then
    if [[ -z "${PUBLIC_PARENT}" ]]; then
      if [[ "${check_only}" == "0" && ! -d /var/www/news-public ]]; then
        die "units reference /var/www/news-public which does not exist; pass --public-parent /var/www/news-public (and --sync-user)"
      elif [[ "${check_only}" == "1" ]]; then
        info "WARN: units reference /var/www/news-public; pass --public-parent /var/www/news-public --sync-user sg-hot-sync on usw1 install"
      fi
    fi
  fi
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
  local skip_systemd="$4"
  local missing=0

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
    die "python binary not found: ${PYTHON_BIN}"
  fi

  validate_layout_paths
  if [[ -n "${TMPFILES_CONF}" ]]; then
    local tf_dir
    tf_dir="$(parse_tmpfiles_runtime_dir "${TMPFILES_CONF}")"
    info "PASS: tmpfiles.d config validated (${TMPFILES_CONF} -> ${tf_dir} 0750 ${APP_USER}:www-data)"
  fi
  if [[ -n "${PUBLIC_PARENT}" && -z "${SYNC_USER}" ]]; then
    die "--public-parent requires --sync-user (never give nginx www-data ownership of static files)"
  fi
  validate_systemd_units_and_users "${skip_systemd}" "${check_only}"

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

  if [[ -x "${RRSYNC_BIN}" ]]; then
    info "PASS: rrsync present (${RRSYNC_BIN})"
  else
    info "WARN: rrsync not found at ${RRSYNC_BIN} (required on server for sgfav-ro)"
    [[ "${check_only}" == "1" ]] || missing=1
  fi

  if command -v "${AGE_BIN}" >/dev/null 2>&1; then
    info "PASS: age binary present ($(command -v "${AGE_BIN}"))"
  else
    info "WARN: age binary not found (install Ubuntu age package per runbook checklist)"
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

ensure_app_user() {
  if ! getent passwd "${APP_USER}" >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin "${APP_USER}"
  fi
  usermod -p '*' --shell /usr/sbin/nologin "${APP_USER}"
  usermod -aG www-data "${APP_USER}"
}

ensure_sync_user() {
  [[ -n "${SYNC_USER}" ]] || return 0
  if ! getent passwd "${SYNC_USER}" >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin "${SYNC_USER}"
  fi
  usermod -p '*' --shell /usr/sbin/nologin "${SYNC_USER}"
  usermod -aG www-data "${SYNC_USER}"
}

ensure_sgfav_ro_user() {
  if ! getent passwd sgfav-ro >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "${RO_HOME}" --no-create-home --shell /bin/sh sgfav-ro
  fi
  usermod -p '*' --shell /bin/sh sgfav-ro
  install -d -o root -g root -m 0755 "${RO_HOME}" "${RO_HOME}/.ssh"
}

install_and_apply_tmpfiles() {
  [[ -n "${TMPFILES_CONF}" ]] || return 0
  local runtime_dir conf_base target_conf
  runtime_dir="$(parse_tmpfiles_runtime_dir "${TMPFILES_CONF}")"
  conf_base="$(basename -- "${TMPFILES_CONF}")"
  if [[ "${conf_base}" == tmpfiles-*.conf ]]; then
    conf_base="${conf_base#tmpfiles-}"
  fi
  target_conf="${TMPFILES_DIR}/${conf_base}"
  install -d -o root -g root -m 0755 "${TMPFILES_DIR}"
  install -o root -g root -m 0644 "${TMPFILES_CONF}" "${target_conf}"
  command -v systemd-tmpfiles >/dev/null 2>&1 || die "systemd-tmpfiles not found (required to apply ${target_conf})"
  systemd-tmpfiles --create "${target_conf}"
  "${PYTHON_BIN}" -I - "${runtime_dir}" "${APP_USER}" <<'PY' || die "runtime dir verification failed for ${runtime_dir}"
import grp, os, pwd, stat, sys
path, app_user = sys.argv[1], sys.argv[2]
st = os.lstat(path)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
    raise SystemExit(1)
if stat.S_IMODE(st.st_mode) != 0o750:
    raise SystemExit(2)
if st.st_uid != pwd.getpwnam(app_user).pw_uid:
    raise SystemExit(3)
if st.st_gid != grp.getgrnam('www-data').gr_gid:
    raise SystemExit(4)
PY
  info "PASS: applied ${target_conf} and verified ${runtime_dir} (${APP_USER}:www-data 0750)"
}

write_ro_authorized_keys() {
  local key="$1"
  local eff_bak="${BACKUPS_DIR:-${SRV_DIR}/backups}"
  local forced_cmd="${RRSYNC_BIN} -ro ${eff_bak}"
  local tmp
  tmp="$(mktemp "${RO_HOME}/.ssh/.authorized_keys.XXXXXX")"
  printf 'restrict,command="%s" %s\n' "${forced_cmd}" "${key}" > "${tmp}"
  chown root:root "${tmp}"
  chmod 0644 "${tmp}"
  mv -f "${tmp}" "${RO_HOME}/.ssh/authorized_keys"
}

install_systemd_units() {
  local units=(shiguang-fav.service shiguang-fav-backup.service shiguang-fav-backup.timer)
  if [[ "${INSTALL_NEWS_SYNC}" == "1" || -n "${SYNC_USER}" ]]; then
    units+=(news-sync.service news-sync.timer)
  fi
  local unit
  for unit in "${units[@]}"; do
    [[ -f "${SYSTEMD_SRC_DIR}/${unit}" ]] || die "missing unit file in ${SYSTEMD_SRC_DIR}: ${unit}"
    install -o root -g root -m 0644 "${SYSTEMD_SRC_DIR}/${unit}" "${SYSTEMD_DIR}/${unit}"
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
      --app-user) [[ $# -ge 2 ]] || die "missing value for --app-user"; APP_USER="$2"; shift 2 ;;
      --sync-user) [[ $# -ge 2 ]] || die "missing value for --sync-user"; SYNC_USER="$2"; shift 2 ;;
      --backups-dir) [[ $# -ge 2 ]] || die "missing value for --backups-dir"; BACKUPS_DIR="$2"; shift 2 ;;
      --public-parent) [[ $# -ge 2 ]] || die "missing value for --public-parent"; PUBLIC_PARENT="$2"; shift 2 ;;
      --systemd-src-dir) [[ $# -ge 2 ]] || die "missing value for --systemd-src-dir"; SYSTEMD_SRC_DIR="$2"; SYSTEMD_SRC_DIR_EXPLICIT=1; shift 2 ;;
      --tmpfiles-conf) [[ $# -ge 2 ]] || die "missing value for --tmpfiles-conf"; TMPFILES_CONF="$2"; shift 2 ;;
      --install-news-sync) INSTALL_NEWS_SYNC=1; shift ;;
      --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON_BIN="$2"; shift 2 ;;
      --skip-systemd) skip_systemd=1; shift ;;
      --check-only|--dry-run) check_only=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  run_precheck "${reader_key_file}" "${age_pub_file}" "${check_only}" "${skip_systemd}"

  local eff_bak="${BACKUPS_DIR:-${SRV_DIR}/backups}"
  local ext_bak=0 unified_root=0
  if is_external_backups_dir; then
    ext_bak=1
  fi
  if paths_equal "${OPT_DIR}" "${SRV_DIR}"; then
    unified_root=1
  fi

  if [[ "${check_only}" == "1" ]]; then
    info "DRY-RUN/CHECK-ONLY complete. Planned layout:"
    if [[ -n "${SYNC_USER}" ]]; then
      info "  users: ${APP_USER} (nologin, SupplementaryGroups=www-data), ${SYNC_USER} (nologin, group www-data), sgfav-ro (rrsync -ro ${eff_bak})"
    else
      info "  users: ${APP_USER} (nologin, SupplementaryGroups=www-data), sgfav-ro (rrsync -ro ${eff_bak})"
    fi
    if [[ "${ext_bak}" == "1" ]]; then
      if [[ "${unified_root}" == "1" ]]; then
        info "  dirs:  ${SRV_DIR} (root:${APP_USER} 0750; unified app root — sgfav-ro excluded)"
        info "         ${OPT_DIR}/releases (root:${APP_USER} 0750)"
      else
        info "  dirs:  ${OPT_DIR}/releases (root:root 0755)"
        info "         ${SRV_DIR} (root:${APP_USER} 0750)"
      fi
      info "         ${SRV_DIR}/db (${APP_USER}:${APP_USER} 0700)"
      info "         ${SRV_DIR}/auth (${APP_USER}:${APP_USER} 0700)"
      info "         $(dirname -- "${eff_bak}") (root:root 0711 if created or /var/lib/shiguang-backups)"
      info "         ${eff_bak} (${APP_USER}:sgfav-ro 2750)"
    else
      info "  dirs:  ${OPT_DIR}/releases (root:root 0755)"
      info "         ${SRV_DIR} (${APP_USER}:sgfav-ro 0750)"
      info "         ${SRV_DIR}/db (${APP_USER}:${APP_USER} 0700)"
      info "         ${SRV_DIR}/auth (${APP_USER}:${APP_USER} 0700)"
      info "         ${eff_bak} (${APP_USER}:sgfav-ro 2750)"
    fi
    info "         ${ETC_DIR} (root:${APP_USER} 0750)"
    if [[ -n "${PUBLIC_PARENT}" ]]; then
      info "         ${PUBLIC_PARENT} (${SYNC_USER}:www-data 2750)"
    fi
    if [[ -n "${TMPFILES_CONF}" ]]; then
      info "  tmpfiles: ${TMPFILES_CONF} -> ${TMPFILES_DIR}/ (applied via systemd-tmpfiles --create before units)"
    fi
    info "  systemd_src: ${SYSTEMD_SRC_DIR} (install=$((1 - skip_systemd)), news_sync=$((INSTALL_NEWS_SYNC || (${#SYNC_USER} > 0))))"
    return 0
  fi

  local reader_key
  reader_key="$(read_ed25519_pubkey "${reader_key_file}")"

  # Strict install sequence (B3 fix):
  #   1) Create users
  #   2) Install and immediately apply tmpfiles.d config & verify /run/<name> 0750
  #   3) Create vault, backup, and optional public-parent directories
  #   4) Install recipient pubkey and sgfav-ro authorized_keys
  #   5) Install systemd units and reload daemon
  ensure_app_user
  ensure_sgfav_ro_user
  ensure_sync_user
  install_and_apply_tmpfiles

  if [[ "${ext_bak}" == "1" ]]; then
    local bak_parent
    bak_parent="$(dirname -- "${eff_bak}")"
    if [[ ! -d "${bak_parent}" || "${bak_parent}" == "/var/lib/shiguang-backups" ]]; then
      install -d -o root -g root -m 0711 "${bak_parent}"
    fi
    if [[ "${unified_root}" == "1" ]]; then
      install -d -o root -g "${APP_USER}" -m 0750 "${SRV_DIR}" "${OPT_DIR}/releases"
    else
      install -d -o root -g root -m 0755 "${OPT_DIR}" "${OPT_DIR}/releases"
      install -d -o root -g "${APP_USER}" -m 0750 "${SRV_DIR}"
    fi
    install -d -o "${APP_USER}" -g "${APP_USER}" -m 0700 "${SRV_DIR}/db" "${SRV_DIR}/auth"
    install -d -o "${APP_USER}" -g sgfav-ro -m 2750 "${eff_bak}"
  else
    install -d -o root -g root -m 0755 "${OPT_DIR}" "${OPT_DIR}/releases"
    install -d -o "${APP_USER}" -g sgfav-ro -m 0750 "${SRV_DIR}"
    install -d -o "${APP_USER}" -g "${APP_USER}" -m 0700 "${SRV_DIR}/db" "${SRV_DIR}/auth"
    install -d -o "${APP_USER}" -g sgfav-ro -m 2750 "${eff_bak}"
  fi
  install -d -o root -g "${APP_USER}" -m 0750 "${ETC_DIR}"

  if [[ -n "${PUBLIC_PARENT}" ]]; then
    install -d -o "${SYNC_USER}" -g www-data -m 2750 "${PUBLIC_PARENT}"
  fi

  if [[ -n "${age_pub_file}" ]]; then
    install -o root -g "${APP_USER}" -m 0640 "${age_pub_file}" "${ETC_DIR}/backup-recipient.pub"
  fi

  write_ro_authorized_keys "${reader_key}"

  if [[ "${skip_systemd}" == "0" ]]; then
    install_systemd_units
  fi

  info "installed: app_user=${APP_USER} opt=${OPT_DIR} srv=${SRV_DIR} backups=${eff_bak} ro_home=${RO_HOME} systemd=$((1 - skip_systemd))"
}

cmd_rollback() {
  local dry_run=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --ro-home) [[ $# -ge 2 ]] || die "missing value for --ro-home"; RO_HOME="$2"; shift 2 ;;
      --srv-dir) [[ $# -ge 2 ]] || die "missing value for --srv-dir"; SRV_DIR="$2"; shift 2 ;;
      --backups-dir) [[ $# -ge 2 ]] || die "missing value for --backups-dir"; BACKUPS_DIR="$2"; shift 2 ;;
      --app-user) [[ $# -ge 2 ]] || die "missing value for --app-user"; APP_USER="$2"; shift 2 ;;
      --python) [[ $# -ge 2 ]] || die "missing value for --python"; PYTHON_BIN="$2"; shift 2 ;;
      --dry-run|--check-only) dry_run=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1" ;;
    esac
  done

  validate_unix_user "app-user" "${APP_USER}"
  reject_var_www_path "ro-home" "${RO_HOME}"
  reject_var_www_path "srv-dir" "${SRV_DIR}"
  local eff_bak="${BACKUPS_DIR:-${SRV_DIR}/backups}"
  reject_var_www_path "backups-dir" "${eff_bak}"

  if [[ "${dry_run}" == "1" ]]; then
    info "DRY-RUN rollback: would stop/disable shiguang-fav-backup.timer and shiguang-fav.service, clear ${RO_HOME}/.ssh/authorized_keys, KEEP all data under ${SRV_DIR} and ${eff_bak}, and PRESERVE ${TMPFILES_DIR}/ configs (so news-sync never breaks after reboot)"
    return 0
  fi

  [[ "$(id -u)" -eq 0 ]] || die "rollback must be run as root"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl disable --now shiguang-fav-backup.timer shiguang-fav.service 2>/dev/null || true
  fi
  if [[ -f "${RO_HOME}/.ssh/authorized_keys" ]]; then
    : > "${RO_HOME}/.ssh/authorized_keys"
  fi
  info "rolled back: services stopped/disabled and sgfav-ro key cleared; DB under ${SRV_DIR}, backups under ${eff_bak}, and ${TMPFILES_DIR}/ configs preserved"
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
