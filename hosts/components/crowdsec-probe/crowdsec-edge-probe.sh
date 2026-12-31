#!/usr/bin/env bash
# Probe the edge VIP from daniel-pi0 once, count the HTTP status and append it to a status file.
# Shipped by homelab-daniel-pi0 (hosts/components/crowdsec-probe); edits are overwritten.
#
# The evidence half of crowdsec's off-cluster verify (D5, *crowdsec's verify from outside the
# cluster*, and its Open question 9). A ban is enforced
# against the connecting address, so only a host the cluster bans can prove the edge enforces
# it. The `crowdsec-verify` Job bans this Pi for a bounded window and reads the 403s this probe
# counts. The counter goes to node_exporter's textfile directory, which Prometheus scrapes as
# `node-pi`. That path never crosses Traefik, which refuses the Pi for the whole ban.
#
# The host name must match a real router: a request matching none 404s without consulting the
# bouncer, and `--resolve` keeps the SNI and the Host header equal. jellyfin's hostname matches
# from any client address.
#
# The counter keeps the name `crowdsec_verify.py:COUNTER` queries. Its running totals live in the
# textfile itself, so they survive a reboot.
#
# The status file is for a person reading the Pi. It is `*.status`, not `*.log`, so
# homelab-log-forwarder does not ship it. It sits on log2ram's tmpfs, bounded by one rename: at
# ~40 B a line, 256 KiB is about four and a half days.
#
# Usage: crowdsec-edge-probe <hostname> <vip>
# Runs as homelab-crowdsec-probe.service, fired by homelab-crowdsec-probe.timer every minute. It
# appends `<UTC time> http=<code>` to /var/log/pi-health/crowdsec-edge-probe.status, with
# `http=000` when no answer came back, and adds one to that status in crowdsec-edge-probe.prom. It
# exits 0 whatever the edge answered, and 1 when it cannot write the counter.
set -uo pipefail

for arg in "$@"; do
  case "$arg" in
    -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
  esac
done

if [[ "$#" -ne 2 ]]; then
  echo "usage: crowdsec-edge-probe <hostname> <vip>" >&2
  exit 2
fi

STATUS_FILE=${CROWDSEC_EDGE_PROBE_FILE:-/var/log/pi-health/crowdsec-edge-probe.status}
PROM_FILE=${TEXTFILE_DIR:-/var/lib/node-exporter-textfile}/crowdsec-edge-probe.prom
COUNTER=loki_process_custom_crowdsec_edge_probe_total
MAX_BYTES=262144

code=$(curl -sk -o /dev/null --max-time 10 -w '%{http_code}' \
  --resolve "$1:443:$2" "https://$1/") || true
[[ -n "$code" ]] || code=000

if [[ -f "$STATUS_FILE" && "$(stat -c %s "$STATUS_FILE")" -ge "$MAX_BYTES" ]]; then
  mv -f "$STATUS_FILE" "$STATUS_FILE.1"
fi
printf '%s http=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$code" >>"$STATUS_FILE"

[[ -f "$PROM_FILE" ]] && previous=$PROM_FILE || previous=/dev/null
tmp=$(mktemp "$PROM_FILE.XXXXXX") || exit 1
trap 'rm -f "$tmp"' EXIT
awk -v counter="$COUNTER" -v code="$code" '
  index($0, counter "{status=\"") == 1 { split($0, part, "\""); total[part[2]] = $2 }
  END {
    total[code]++
    print "# HELP " counter " Edge VIP probes from daniel-pi0, by the HTTP status the edge answered."
    print "# TYPE " counter " counter"
    for (status in total) printf "%s{status=\"%s\"} %d\n", counter, status, total[status]
  }' "$previous" >"$tmp" && chmod 0644 "$tmp" && mv "$tmp" "$PROM_FILE"
