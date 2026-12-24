#!/bin/sh
# Pull new X inbox packages from the DO drop box into the Mac mini internal-disk stage.
#
#   x_inbox_pull.sh [--dry-run] [--check-only] [--dest DIR]
#
# Primary target is STAGE on the Mac mini internal disk ($HOME/projects/shiguang-news-publish/x-inbox-stage),
# which the :05 publisher (tools/mac_publish.py) reads directly as REBANG_X_INBOX:
#   - Validates STAGE (and every ancestor from HOME down to STAGE) before rsync AND
#     before 40-day cleanup: no symlinks, no external-volume aliases, same st_dev as HOME,
#     owner match, and mode & 0o022 == 0 (allows production default 0755; rejects 0775/0777).
#   - rsync (read-only identity xinbox-ro, rrsync -ro on DO) mirrors x-posts-*.json
#     into STAGE (--ignore-existing, no dot files, no subdirectories).
#   - STAGE keeps 40 days (DO keeps 30), so nothing is fetched twice.
#   - Default launchd runs NEVER access external /Volumes paths (avoiding macOS TCC prompts/hangs).
#   - Optional --dest DIR manually mirrors staged packages via x_inbox_copy.py without blocking STAGE.
# Failures are only logged (launchd keeps stdout/stderr); the :05 publish does not depend on it.
set -u
umask 022

BASE=$HOME/projects/shiguang-news-publish
DEST=
STAGE=${X_INBOX_PULL_STAGE:-$BASE/x-inbox-stage}
PYTHON=${X_INBOX_PULL_PYTHON:-$BASE/venv/bin/python3}
PRUNE_PYTHON=${X_INBOX_PULL_PRUNE_PYTHON:-/usr/bin/python3}
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
COPY=$SCRIPT_DIR/x_inbox_copy.py
if [ -n "${X_INBOX_PULL_PRIVATE_FILE:-}" ]; then
    PRIVATE_FILE=$X_INBOX_PULL_PRIVATE_FILE
elif [ -f "$SCRIPT_DIR/../rebang/private_file.py" ]; then
    PRIVATE_FILE=$SCRIPT_DIR/../rebang/private_file.py
else
    PRIVATE_FILE=$BASE/checkout/rebang/private_file.py
fi
KEY=${X_INBOX_PULL_KEY:-$HOME/.ssh/shiguang_xinbox_ro_do}
REMOTE=${X_INBOX_PULL_REMOTE:-xinbox-ro@159.65.11.18}
DRY=
CHECK_ONLY=0

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY='-n -v'; shift ;;
        --check-only) CHECK_ONLY=1; shift ;;
        --dest) [ $# -ge 2 ] && [ -n "$2" ] || { echo 'missing value for --dest' >&2; exit 2; }; DEST=$2; shift 2 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
fail() { echo "$(stamp) x-inbox-pull fail: $*" >&2; exit 1; }

normalize_abs_path() {
    p=$1
    case "$p" in
        /*) ;;
        *) return 1 ;;
    esac
    case "/$p/" in
        */../*|*/./*) return 1 ;;
    esac
    p=$(printf '%s' "$p" | tr -s '/')
    while [ "$p" != '/' ] && [ "${p%/}" != "$p" ]; do
        p=${p%/}
    done
    printf '%s' "$p"
}

is_external_volume_alias() {
    low=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')
    case "$low" in
        /volumes|/volumes/*|/system/volumes/data/volumes|/system/volumes/data/volumes/*) return 0 ;;
        *) return 1 ;;
    esac
}

stat_info() {
    if stat -f '%d %u %Lp' "$1" >/dev/null 2>&1; then
        stat -f '%d %u %Lp' "$1"
    else
        stat -c '%d %u %a' "$1"
    fi
}

is_darwin_system_link() {
    [ "$(uname -s)" = 'Darwin' ] || return 1
    case "$1" in
        /var) [ -L /var ] && [ "$(readlink /var 2>/dev/null)" = 'private/var' ] ;;
        /tmp) [ -L /tmp ] && [ "$(readlink /tmp 2>/dev/null)" = 'private/tmp' ] ;;
        *) return 1 ;;
    esac
}

validate_stage_strings() {
    HOME_NORM=$(normalize_abs_path "$HOME") || fail "HOME must be a normalized absolute path: $HOME"
    is_external_volume_alias "$HOME_NORM" && fail "HOME must stay on internal disk: $HOME_NORM"
    STAGE_NORM=$(normalize_abs_path "$STAGE") || fail "stage must be a normalized absolute path without '..': $STAGE"
    is_external_volume_alias "$STAGE_NORM" && fail "stage must stay on internal disk: $STAGE_NORM"
    STAGE=$STAGE_NORM
}

validate_stage_fs() {
    require_exists=${1:-0}
    my_uid=$(id -u)

    [ -L "$HOME_NORM" ] && fail "HOME must not be a symlink: $HOME_NORM"
    [ -d "$HOME_NORM" ] || fail "HOME directory missing: $HOME_NORM"
    home_stat=$(stat_info "$HOME_NORM") || fail "cannot stat HOME: $HOME_NORM"
    IFS=' ' read -r home_dev home_uid home_mode <<EOF
$home_stat
EOF
    if [ "$home_uid" != "$my_uid" ] && [ "$home_uid" != '0' ]; then
        fail "HOME owned by unexpected user ($home_uid): $HOME_NORM"
    fi
    if [ "$(( 0$home_mode & 022 ))" -ne 0 ]; then
        fail "HOME must not be group/other writable (mode=$home_mode): $HOME_NORM"
    fi

    # Walk every path component from / down to STAGE_NORM without following symlinks.
    cur=''
    old_ifs=$IFS
    set -f
    IFS='/'
    # shellcheck disable=SC2086
    set -- $STAGE_NORM
    IFS=$old_ifs
    set +f
    for part in "$@"; do
        [ -n "$part" ] || continue
        cur="$cur/$part"
        if is_darwin_system_link "$cur"; then
            continue
        fi
        [ -L "$cur" ] && fail "symlink forbidden in stage path: $cur"
        if [ ! -e "$cur" ]; then
            if [ "$require_exists" -eq 1 ]; then
                fail "stage path missing: $cur"
            fi
            break
        fi
        [ -d "$cur" ] || fail "not a directory in stage path: $cur"
        part_stat=$(stat_info "$cur") || fail "cannot stat stage path: $cur"
        IFS=' ' read -r dev uid mode <<EOF
$part_stat
EOF
        in_strict=0
        case "$cur" in
            "$HOME_NORM"|"$HOME_NORM"/*|"$STAGE_NORM") in_strict=1 ;;
        esac
        if [ "$in_strict" -eq 1 ]; then
            [ "$dev" = "$home_dev" ] || fail "stage path is on a different device than HOME: $cur"
            if [ "$cur" = "$HOME_NORM" ]; then
                [ "$uid" = "$my_uid" ] || [ "$uid" = '0' ] || fail "HOME owned by unexpected user ($uid): $cur"
            else
                [ "$uid" = "$my_uid" ] || fail "stage path not owned by current user ($uid): $cur"
            fi
            [ "$(( 0$mode & 022 ))" -eq 0 ] || fail "stage path must not be group/other writable (mode=$mode): $cur"
        else
            [ "$uid" = '0' ] || [ "$uid" = "$my_uid" ] || fail "unsafe ancestor owner ($uid): $cur"
            # Allow root-owned sticky system temp directories (e.g. /tmp 1777) strictly above HOME.
            if [ "$(( 0$mode & 022 ))" -ne 0 ]; then
                if [ "$uid" != '0' ] || [ "$(( 0$mode & 01000 ))" -eq 0 ]; then
                    fail "ancestor must not be group/other writable (mode=$mode): $cur"
                fi
            fi
        fi
    done
}

validate_stage_strings
[ -r "$KEY" ] || fail 'key not readable'
if [ -n "$DEST" ]; then
    [ -x "$PYTHON" ] || fail "python not executable: $PYTHON"
    [ -f "$COPY" ] || fail "missing $COPY"
fi
[ -x "$PRUNE_PYTHON" ] || fail "prune python not executable: $PRUNE_PYTHON"
[ -f "$PRIVATE_FILE" ] || fail "missing private_file helper: $PRIVATE_FILE"
validate_stage_fs 0

# Verify via rebang/private_file.py openat(O_NOFOLLOW|O_DIRECTORY) guard as well.
"$PRUNE_PYTHON" -I - "$PRIVATE_FILE" "$STAGE" "$HOME_NORM" <<'PY' || fail "stage internal-disk guard rejected: $STAGE"
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('rebang_private_file', sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
try:
    fd = mod.open_verified_dir(sys.argv[2], home=sys.argv[3], internal_only=True, require_exists=False)
    if fd is not None:
        os.close(fd)
except (mod.PrivateFileError, OSError) as exc:
    sys.stderr.write(f'stage guard refused: {exc}\n')
    sys.exit(1)
PY

if [ "$CHECK_ONLY" -eq 1 ]; then
    echo "$(stamp) x-inbox-pull check ok: stage=$STAGE"
    exit 0
fi

mkdir -p -m 0755 "$STAGE" || fail "cannot create stage $STAGE"
validate_stage_fs 1

/usr/bin/rsync $DRY -rt --ignore-existing --max-size=5242880 --timeout=120 \
    --exclude='.*' --include='x-posts-*.json' --exclude='*' \
    -e "/usr/bin/ssh -F none -i $KEY -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$HOME/.ssh/known_hosts -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4" \
    "$REMOTE:./" "$STAGE/"
rc=$?
if [ "$rc" -ne 0 ]; then
    if [ -n "$DEST" ]; then
        echo "$(stamp) x-inbox-pull fail: rsync exit $rc (copying what is already staged)" >&2
    else
        echo "$(stamp) x-inbox-pull fail: rsync exit $rc" >&2
    fi
fi

# Optional manual mirror to --dest (skipped by default launchd runs).
crc=0
summary=
if [ -n "$DEST" ]; then
    summary=$("$PYTHON" -I "$COPY" "$STAGE" "$DEST" ${DRY:+--dry-run})
    crc=$?
fi

# Prune >40d regular packages and count remaining strictly through one verified dir_fd (zero path TOCTOU).
staged=$("$PRUNE_PYTHON" -I - "$PRIVATE_FILE" "$STAGE" "$HOME_NORM" "${DRY:+1}" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location('rebang_private_file', sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
try:
    remaining, _deleted = mod.prune_verified_stage(
        sys.argv[2], home=sys.argv[3], max_age_days=40, dry_run=bool(sys.argv[4]),
    )
except (mod.PrivateFileError, OSError) as exc:
    sys.stderr.write(f'stage prune refused: {exc}\n')
    sys.exit(1)
print(remaining)
PY
) || fail "stage prune refused: $STAGE"

if [ "$rc" -eq 0 ] && [ "$crc" -eq 0 ]; then
    echo "$(stamp) x-inbox-pull ok${DRY:+ (dry-run)}: staged=$staged${summary:+ $summary}"
    exit 0
fi
echo "$(stamp) x-inbox-pull fail: rsync=$rc copy=$crc staged=$staged${summary:+ $summary}" >&2
[ "$rc" -ne 0 ] && exit "$rc"
exit "$crc"
