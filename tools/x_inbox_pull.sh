#!/bin/sh
# Pull new X inbox packages from the DO drop box into the Mac mini internal-disk stage.
#
#   x_inbox_pull.sh [--dry-run] [--dest DIR]
#
# Primary target is STAGE on the Mac mini internal disk ($HOME/projects/shiguang-news-publish/x-inbox-stage),
# which the :05 publisher (tools/mac_publish.py) reads directly as REBANG_X_INBOX:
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
COPY=$(dirname -- "$0")/x_inbox_copy.py
KEY=${X_INBOX_PULL_KEY:-$HOME/.ssh/shiguang_xinbox_ro_do}
REMOTE=${X_INBOX_PULL_REMOTE:-xinbox-ro@159.65.11.18}
DRY=

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY='-n -v'; shift ;;
        --dest) [ $# -ge 2 ] && [ -n "$2" ] || { echo 'missing value for --dest' >&2; exit 2; }; DEST=$2; shift 2 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
fail() { echo "$(stamp) x-inbox-pull fail: $*" >&2; exit 1; }

case "$STAGE" in
    ''|/Volumes|/Volumes/*) fail "stage must stay on internal disk: $STAGE" ;;
esac
case "/$STAGE/" in
    */../*) fail "stage must not contain '..': $STAGE" ;;
esac

[ -r "$KEY" ] || fail 'key not readable'
if [ -n "$DEST" ]; then
    [ -x "$PYTHON" ] || fail "python not executable: $PYTHON"
    [ -f "$COPY" ] || fail "missing $COPY"
fi
[ -L "$STAGE" ] && fail "stage is a symlink: $STAGE"
mkdir -p -m 0755 "$STAGE" || fail "cannot create stage $STAGE"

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
[ -n "$DRY" ] || find "$STAGE" -maxdepth 1 -type f -name 'x-posts-*.json' -mtime +40 -delete
staged=$(find "$STAGE" -maxdepth 1 -type f -name 'x-posts-*.json' | wc -l | tr -d ' ')

if [ "$rc" -eq 0 ] && [ "$crc" -eq 0 ]; then
    echo "$(stamp) x-inbox-pull ok${DRY:+ (dry-run)}: staged=$staged${summary:+ $summary}"
    exit 0
fi
echo "$(stamp) x-inbox-pull fail: rsync=$rc copy=$crc staged=$staged${summary:+ $summary}" >&2
[ "$rc" -ne 0 ] && exit "$rc"
exit "$crc"
