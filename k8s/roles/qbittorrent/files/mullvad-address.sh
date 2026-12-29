#!/bin/bash
# Keep a bad answer from Mullvad's API out of the sidecar's WireGuard config.
#
# The Mullvad mod writes whatever api.mullvad.net answers as the tunnel's `Address`, an error
# body included, and wg-quick then refuses the config. Mullvad gives each key one fixed address,
# so this script saves the address of every good start and puts it back after a bad one. With
# nothing saved for the key, it leaves the config as it is and the tunnel start fails.
#
# Usage: mullvad-address.sh (no arguments)
# The image runs it from /custom-cont-init.d, after the mod wrote the config and before
# wg-quick reads it. It prints no part of the API's answer, the private key or the account.
set -euo pipefail

for arg in "$@"; do
  case "$arg" in
    -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
  esac
done

log() { echo "[mullvad-address] $*"; }

link=/config/wg_confs/wg0.conf
saved=/modcache/mullvad-address

if [ ! -f "$link" ]; then
    log "the mod wrote no config; nothing to check"
    exit 0
fi
# The mod's path is a symlink, which an edit in place would replace with a file.
conf=$(readlink -f "$link")

is_address() {
    [[ "$1" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/32$ ]]
}

umask 077
pubkey=$(sed -n 's/^PrivateKey = //p' "$conf" | wg pubkey)
# An error page can span lines, so the answer is all the text up to the DNS line.
address=$(sed -n '/^Address = /,/^DNS = /{/^DNS = /!p;}' "$conf" | sed '1s/^Address = //')

if is_address "$address"; then
    echo "$pubkey $address" > "$saved.tmp"
    mv "$saved.tmp" "$saved"
    log "Mullvad's API gave an address; saved it"
    exit 0
fi

saved_key="" saved_address=""
if [ -f "$saved" ]; then
    read -r saved_key saved_address < "$saved" || true
fi
if [ "$saved_key" != "$pubkey" ] || ! is_address "$saved_address"; then
    log "WARNING: Mullvad's API gave no address and none is saved for this key; the tunnel will not start"
    exit 1
fi

awk -v address="$saved_address" '
    /^Address = / { print "Address = " address; skip = 1; next }
    /^DNS = / { skip = 0 }
    !skip
' "$conf" > "$conf.tmp"
mv "$conf.tmp" "$conf"
log "WARNING: Mullvad's API gave no address; using the saved ${saved_address}"
