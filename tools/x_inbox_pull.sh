#!/bin/sh
# Pull new X inbox packages from the DO drop box into the Mac mini inbox.
#
#   x_inbox_pull.sh [--dry-run] [--dest DIR]
#
# Two steps, because macOS privacy (TCC) refuses /bin/sh, find and rsync access
# to /Volumes/kwin_SSD from a LaunchDaemon, while the publish venv's Python is
# allowed (that is how the :05 publish reads the same inbox):
#   1. rsync (read-only identity xinbox-ro, rrsync -ro on DO) mirrors
#      x-posts-*.json into STAGE on the internal disk. --ignore-existing, no
#      dot files, no subdirectories.
#   2. x_inbox_copy.py, run with that Python, copies packages DEST lacks
#      (temp dot file + link(), never overwrites, never deletes in DEST).
# STAGE keeps 40 days (DO keeps 30), so nothing is fetched twice. If DEST is
# missing (SSD not mounted) step 2 skips and catches up next round. Failures are
# only logged (launchd keeps stdout/stderr); the :05 publish does not depend on it.
set -u
umask 022

BASE=$HOME/projects/shiguang-news-publish
DEST=/Volumes/kwin_SSD/Development/shiguang-data/x-inbox
STAGE=${X_INBOX_PULL_STAGE:-$BASE/x-inbox-stage}
PYTHON=${X_INBOX_PULL_PYTHON:-$BASE/venv/bin/python3}
COPY=$(dirname -- "$0")/x_inbox_copy.py
KEY=${X_INBOX_PULL_KEY:-$HOME/.ssh/shiguang_xinbox_ro_do}
REMOTE=${X_INBOX_PULL_REMOTE:-xinbox-ro@159.65.11.18}
DRY=

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY='-n -v'; shift ;;
        --dest) [ $# -ge 2 ] || { echo 'missing value for --dest' >&2; exit 2; }; DEST=$2; shift 2 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
fail() { echo "$(stamp) x-inbox-pull fail: $*" >&2; exit 1; }

[ -r "$KEY" ] || fail 'key not readable'
[ -x "$PYTHON" ] || fail "python not executable: $PYTHON"
[ -f "$COPY" ] || fail "missing $COPY"
[ -L "$STAGE" ] && fail "stage is a symlink: $STAGE"
mkdir -p -m 0755 "$STAGE" || fail "cannot create stage $STAGE"

/usr/bin/rsync $DRY -rt --ignore-existing --max-size=5242880 --timeout=120 \
    --exclude='.*' --include='x-posts-*.json' --exclude='*' \
    -e "/usr/bin/ssh -F none -i $KEY -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$HOME/.ssh/known_hosts -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4" \
    "$REMOTE:./" "$STAGE/"
rc=$?
[ "$rc" -eq 0 ] || echo "$(stamp) x-inbox-pull fail: rsync exit $rc (copying what is already staged)" >&2

# Copy even after an rsync failure: earlier staged packages may still be missing in DEST.
summary=$("$PYTHON" -I "$COPY" "$STAGE" "$DEST" ${DRY:+--dry-run})
crc=$?
[ -n "$DRY" ] || find "$STAGE" -maxdepth 1 -type f -name 'x-posts-*.json' -mtime +40 -delete

if [ "$rc" -eq 0 ] && [ "$crc" -eq 0 ]; then
    echo "$(stamp) x-inbox-pull ok${DRY:+ (dry-run)}: $summary"
    exit 0
fi
echo "$(stamp) x-inbox-pull fail: rsync=$rc copy=$crc $summary" >&2
[ "$rc" -ne 0 ] && exit "$rc"
exit "$crc"
