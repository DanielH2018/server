#!/usr/bin/env bash
# Push the log entries rsyslogd writes to stdin to a Loki, one request per transaction.
# Shipped by homelab-daniel-pi0 (hosts/components/pi-log-forwarder); edits are overwritten.
#
# Usage: log-forwarder-push <push URL>
# rsyslogd's omprog action runs it for homelab-log-forwarder.service and speaks the omprog
# transaction protocol: BEGIN TRANSACTION, one Loki stream object per line, COMMIT TRANSACTION. It
# answers OK, or DEFER_COMMIT for an entry it holds. Any other answer makes rsyslogd keep the
# batch and send it again.
#
# Loki answers 400 after it stored every entry it accepts, 413 to a request that is too large, and
# 422 to one with no valid stream, so a retry of any of them cannot succeed. Those are acknowledged
# and logged with `logger`, because rsyslogd discards this program's stderr. Every other failure is
# retried, the 403 Traefik gives this host during a crowdsec-verify ban included.
set -uo pipefail

for arg in "$@"; do
  case "$arg" in
    -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
  esac
done

url=${1:?usage: log-forwarder-push <push URL>}
batch=""

push() {
  local reply code
  reply=$(printf '{"streams":[%s]}' "${batch%,}" |
    curl -s --max-time 30 -H 'Content-Type: application/json' --data-binary @- \
      -w '\n%{http_code}' "$url")
  code=${reply##*$'\n'}
  case "$code" in
    2??) ;;
    400 | 413 | 422) logger -p daemon.warning -t log-forwarder-push "Loki refused entries: HTTP $code ${reply:0:300}" ;;
    *) return 1 ;;
  esac
}

echo OK
while IFS= read -r line; do
  case "$line" in
    "BEGIN TRANSACTION") batch=""; echo OK ;;
    "COMMIT TRANSACTION")
      if [[ -z "$batch" ]] || push; then
        echo OK
      else
        # rsyslogd sends a refused batch again at once, whatever its action.resumeInterval.
        sleep "${LOG_FORWARDER_RETRY_PAUSE:-30}"
        echo "the push failed"
      fi
      ;;
    *) batch+="$line,"; echo DEFER_COMMIT ;;
  esac
done
