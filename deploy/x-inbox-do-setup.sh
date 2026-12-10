#!/bin/sh
# Install the X inbox drop box on DO. Run as root from a directory holding the
# reviewed deploy/ files. Idempotent; never touches existing package files.
#
#   sh x-inbox-do-setup.sh install  --writer-key WRITER.pub --reader-key READER.pub [--no-cron]
#   sh x-inbox-do-setup.sh rollback   # disable both keys and the retention cron; keep data
#
# Layout:
#   /srv/shiguang-data/x-inbox        xinbox:xinbox-ro 2750 (only xinbox writes; xinbox-ro reads)
#   /usr/local/libexec/x-inbox-receive  forced command for xinbox (root:root 0755)
#   /var/lib/xinbox/.ssh/authorized_keys     root-owned; restrict,command=receiver
#   /var/lib/xinbox-ro/.ssh/authorized_keys  root-owned; restrict,command=rrsync -ro
#   /etc/cron.d/shiguang-x-inbox-retention   daily: drop packages older than 30 days
set -eu
umask 022

INBOX=/srv/shiguang-data/x-inbox
RECEIVER=/usr/local/libexec/x-inbox-receive
CRON=/etc/cron.d/shiguang-x-inbox-retention
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

die() { printf '%s\n' "$*" >&2; exit 2; }
[ "$(id -u)" = 0 ] || die 'run as root'

# A single ed25519 public key line with nothing else (no options, no extra lines).
read_pubkey() {
    [ -f "$1" ] || die "missing key file: $1"
    [ "$(wc -l < "$1" | tr -d ' ')" -le 1 ] || die "key file must hold one line: $1"
    key=$(tr -d '\n' < "$1")
    printf '%s\n' "$key" | grep -Eq '^ssh-ed25519 [A-Za-z0-9+/]{68} [A-Za-z0-9._@-]+$' \
        || die "not a plain ed25519 public key line: $1"
    printf '%s' "$key"
}

ensure_user() {  # name home
    if ! getent passwd "$1" >/dev/null; then
        useradd --system --user-group --home-dir "$2" --no-create-home --shell /bin/sh "$1"
    fi
    usermod -p '*' "$1"  # no password at all; key login only
    install -d -o root -g root -m 0755 "$2" "$2/.ssh"
}

write_keys() {  # home line
    tmp=$(mktemp "$1/.ssh/.authorized_keys.XXXXXX")
    printf '%s\n' "$2" > "$tmp"
    chown root:root "$tmp"; chmod 0644 "$tmp"
    mv -f "$tmp" "$1/.ssh/authorized_keys"
}

install_all() {
    writer= reader= cron=1
    while [ $# -gt 0 ]; do
        case "$1" in
            --writer-key) [ $# -ge 2 ] || die 'missing value'; writer=$(read_pubkey "$2"); shift 2 ;;
            --reader-key) [ $# -ge 2 ] || die 'missing value'; reader=$(read_pubkey "$2"); shift 2 ;;
            --no-cron) cron=0; shift ;;
            *) die "unknown option: $1" ;;
        esac
    done
    [ -n "$writer" ] && [ -n "$reader" ] || die 'need --writer-key and --reader-key'
    [ -x /usr/bin/rrsync ] || die 'missing /usr/bin/rrsync'
    [ -f "$HERE/x-inbox-receive.py" ] || die 'missing x-inbox-receive.py next to this script'

    ensure_user xinbox /var/lib/xinbox
    ensure_user xinbox-ro /var/lib/xinbox-ro
    install -d -o root -g root -m 0755 /srv/shiguang-data
    install -d -o xinbox -g xinbox-ro -m 2750 "$INBOX"
    install -o root -g root -m 0755 "$HERE/x-inbox-receive.py" "$RECEIVER"

    write_keys /var/lib/xinbox "restrict,command=\"$RECEIVER $INBOX\" $writer"
    write_keys /var/lib/xinbox-ro "restrict,command=\"/usr/bin/rrsync -ro $INBOX\" $reader"

    if [ "$cron" = 1 ]; then
        tmp=$(mktemp /etc/cron.d/.x-inbox.XXXXXX)
        cat > "$tmp" <<EOF
# Shiguang X inbox retention (deploy/x-inbox-do-setup.sh). Packages are immutable;
# keep 30 days on DO (the Mac mini keeps its own copies). Also drop stale upload temps.
SHELL=/bin/sh
PATH=/usr/bin:/bin
17 3 * * * xinbox find $INBOX -maxdepth 1 -type f -name 'x-posts-*.json' -mtime +30 -delete; find $INBOX -maxdepth 1 -type f -name '.x-posts-*.tmp' -mmin +1440 -delete
EOF
        chmod 0644 "$tmp"
        mv -f "$tmp" "$CRON"
    fi
    echo "installed: inbox=$INBOX receiver=$RECEIVER cron=$cron"
}

rollback() {
    # Keys first: after this no one can write or pull. Data stays for later inspection.
    for home in /var/lib/xinbox /var/lib/xinbox-ro; do
        [ ! -f "$home/.ssh/authorized_keys" ] || : > "$home/.ssh/authorized_keys"
    done
    rm -f "$CRON"
    echo 'rolled back: keys disabled, retention cron removed; data and users kept'
}

case "${1:-}" in
    install) shift; install_all "$@" ;;
    rollback) rollback ;;
    *) die 'usage: x-inbox-do-setup.sh install --writer-key F --reader-key F [--no-cron] | rollback' ;;
esac
