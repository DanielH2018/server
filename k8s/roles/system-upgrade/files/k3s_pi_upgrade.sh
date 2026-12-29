#!/bin/sh
# The two steps of the `k3s-pi` Plan's Job, which upgrades k3s on daniel-pi5.
#
# Runs in the rancher/k3s-upgrade image. `builder.py:pi_plan` passes this text to `sh -c`, so the
# Pi needs no host package for it.
#
# Usage: k3s_pi_upgrade.sh prepare|upgrade
#   prepare  Waits until the node is Ready, its disk has room and daniel-box runs the version.
#   upgrade  Checks the image's k3s against K3S_SHA256, then installs it with the image's script.
#
# Each step ends in `exec`. upgrade.sh finds k3s by grepping every command line on the host, and
# a shell that still carried this text would match as a second k3s.
set -eu

HOST="${HOST:-/host}"
NEW_K3S="${NEW_K3S:-/opt/k3s}"
UPGRADE_SH="${UPGRADE_SH:-/bin/upgrade.sh}"
POLL_S="${POLL_S:-60}"
# The new binary, the tree it unpacks and the old one beside them, with room to spare.
MIN_FREE_KB=2097152

node_ready() {
  ready=$("$NEW_K3S" kubectl get node "$NODE_NAME" \
    -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}') || ready=unread
  [ "$ready" = True ] || {
    echo "waiting: node $NODE_NAME is Ready=$ready"
    return 1
  }
}

disk_has_room() {
  for dir in "$HOST/usr/local/bin" "$HOST/var/lib/rancher"; do
    free=$(df -Pk "$dir" | awk 'NR == 2 { print $4 }')
    [ "${free:-0}" -ge "$MIN_FREE_KB" ] || {
      echo "waiting: $dir has ${free:-no reading of} KiB free, under $MIN_FREE_KB"
      return 1
    }
  done
}

sum_of() {
  sha256sum "$1" | awk '{ print $1 }'
}

case "${1:-}" in
  prepare)
    # A wait, never a failure: SUC does not run a failed Job again.
    until node_ready && disk_has_room; do sleep "$POLL_S"; done
    exec "$UPGRADE_SH" prepare k3s-server
    ;;
  upgrade)
    new=$(sum_of "$NEW_K3S")
    [ "$new" = "$K3S_SHA256" ] || {
      echo "REFUSED: the image's k3s hashes to $new, the release's sum is $K3S_SHA256" >&2
      exit 1
    }
    installed=$("$HOST/usr/local/bin/k3s" -v | awk 'NR == 1 { print $3 }' | tr + -)
    old=$(sum_of "$HOST/usr/local/bin/k3s")
    if [ "$installed" = "$SYSTEM_UPGRADE_PLAN_LATEST_VERSION" ] && [ "$old" != "$new" ]; then
      echo "REFUSED: the node's k3s says $installed and hashes to $old, not $K3S_SHA256" >&2
      exit 1
    fi
    exec "$UPGRADE_SH" upgrade
    ;;
  --help | -h)
    echo "usage: k3s_pi_upgrade.sh prepare|upgrade"
    ;;
  *)
    echo "usage: k3s_pi_upgrade.sh prepare|upgrade" >&2
    exit 2
    ;;
esac
