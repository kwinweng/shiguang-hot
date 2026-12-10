#!/bin/sh
# Pull new X inbox packages from the DO drop box into the Mac mini inbox.
#
#   x_inbox_pull.sh [--dry-run] [--dest DIR]
#
# Read-only identity xinbox-ro (rrsync -ro on DO). Copies only x-posts-*.json,
# never dot files, never overwrites (--ignore-existing), never deletes. rsync
# temp files are dot files, which the reader ignores. Failures are only logged
# (launchd keeps stdout/stderr); the :05 publish does not depend on this job.
set -u
umask 022

DEST=/Volumes/kwin_SSD/Development/shiguang-data/x-inbox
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
count() { find "$DEST" -maxdepth 1 -type f -name 'x-posts-*.json' | wc -l | tr -d ' '; }

# Never create the inbox: if the SSD is not mounted, skip this round.
if [ ! -d "$DEST" ] || [ -L "$DEST" ]; then
    echo "$(stamp) x-inbox-pull skip: destination missing or a symlink: $DEST" >&2
    exit 0
fi
[ -r "$KEY" ] || { echo "$(stamp) x-inbox-pull fail: key not readable" >&2; exit 1; }

before=$(count)
/usr/bin/rsync $DRY -rt --ignore-existing --max-size=5242880 --timeout=120 \
    --exclude='.*' --include='x-posts-*.json' --exclude='*' \
    -e "/usr/bin/ssh -F none -i $KEY -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$HOME/.ssh/known_hosts -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4" \
    "$REMOTE:./" "$DEST/"
rc=$?
after=$(count)
if [ "$rc" -eq 0 ]; then
    echo "$(stamp) x-inbox-pull ok${DRY:+ (dry-run)}: new=$((after - before)) total=$after"
else
    echo "$(stamp) x-inbox-pull fail: rsync exit $rc new=$((after - before))" >&2
fi
exit "$rc"
