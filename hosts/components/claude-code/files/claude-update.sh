#!/usr/bin/env bash
# Update the Claude Code that ~/.local/bin/claude starts, and record whether it worked.
#
# Usage: claude-update [-h|--help]
# homelab-claude-update.timer runs it as the operator every Sunday. To run it by hand, start
# homelab-claude-update.service, which carries the host's settings. It runs `claude update` for at
# most 240 seconds, then starts the installed version once. After a failure it points the launcher
# back at the version it found. Meanwhile it holds ~/.local/state/claude-update.lock, which a
# fan-out batch waits for before it starts a session. It logs a `status=<up|down>` line under the
# claude-update tag and writes claude-update.prom for node_exporter's textfile collector
# (TEXTFILE_DIR, default /var/lib/node-exporter-textfile). Prometheus's ClaudeUpdateFailed and
# ClaudeUpdateNotReporting rules page from that file.
#
# CLAUDE_UPDATE_AFTER names a host that updates first. With it set, this run updates only when a
# Prometheus of CLAUDE_UPDATE_PROM_URLS (space-separated) holds a good claude-update run of that
# host from the last day. Otherwise it changes nothing and its verdict is down.
#
# Exit 0 = the verdict was written, up or down; 1 = it could not be, or another run holds the lock.
set -uo pipefail

for arg in "$@"; do
  case "$arg" in
    -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
  esac
done

# shellcheck source=/dev/null
source "${HOMELAB_LIB_DIR:-/usr/lib/homelab}/homelab-check-lib.sh" || {
  echo "homelab-check-lib.sh missing — install the host package" >&2
  exit 1
}

# A week (604800s) plus 2h slack for a run longer than the last; move it with the timer.
DEADLINE_S=612000
# The update and two version checks, each with the 5 seconds `timeout` allows after TERM, and one
# query per Prometheus URL end inside the unit's 5-minute limit, so a hang still leaves a verdict
# and the launcher restored.
LIMIT_S=240
VERSION_LIMIT_S=15
QUERY_LIMIT_S=5
# The host CLAUDE_UPDATE_AFTER names runs earlier the same day. Last week's good run is no evidence
# for this week's release.
AFTER_MAX_AGE_S=86400

# scripts/dev/fanout_lib/update_wait.py names the same file. Each `claude` below closes the
# descriptor, so a process the update leaves behind cannot hold up every batch.
LOCK="$HOME/.local/state/claude-update.lock"
mkdir -p "${LOCK%/*}"
if ! { exec 9>"$LOCK" && flock -n 9; }; then
  echo "cannot lock ${LOCK}: another claude-update runs, or the file cannot be opened" >&2
  exit 1
fi

# True when no host goes first, or when the one that does has a good run from the last day.
first_host_is_good() {
  [[ -n "${CLAUDE_UPDATE_AFTER:-}" ]] || return 0
  local run="{check=\"claude-update\",origin=\"${CLAUDE_UPDATE_AFTER}\"}" query url urls answer
  query="homelab_check_success${run} == 1 and on (origin)"
  query+=" time() - homelab_check_last_run_timestamp_seconds${run} < ${AFTER_MAX_AGE_S}"
  read -ra urls <<<"${CLAUDE_UPDATE_PROM_URLS:-}"
  for url in "${urls[@]}"; do
    answer=$(curl -fsG -m "$QUERY_LIMIT_S" --data-urlencode "query=${query}" "$url/api/v1/query") || continue
    # A comparison that is false returns no sample.
    grep -q '"value":\[' <<<"$answer" && return 0
  done
  return 1
}

LAUNCHER="$HOME/.local/bin/claude"
FOUND=$(readlink "$LAUNCHER")
STATUS=down SUCCESS=0
if first_host_is_good; then
  BEFORE=$(timeout -k 5 "$VERSION_LIMIT_S" "$LAUNCHER" --version </dev/null 2>&1 9>&-)

  OUT=$(timeout -k 5 "$LIMIT_S" "$LAUNCHER" update </dev/null 2>&1 9>&-)
  RC=$?
  echo "$OUT"

  # Exit 0 alone does not say the version is current, so one of the command's two documented result
  # lines has to be there too.
  if ((RC == 0)) && grep -qE 'to version [0-9]|is up to date' <<<"$OUT" \
    && AFTER=$(timeout -k 5 "$VERSION_LIMIT_S" "$LAUNCHER" --version </dev/null 2>&1 9>&-); then
    STATUS=up SUCCESS=1
    MSG="was ${BEFORE}, is ${AFTER}"
  else
    if [[ -n "$FOUND" && "$(readlink "$LAUNCHER")" != "$FOUND" ]]; then
      # Renamed into place, so a session starting at this moment always finds a launcher.
      ln -sfn "$FOUND" "$LAUNCHER.restore" && mv -T "$LAUNCHER.restore" "$LAUNCHER"
    fi
    MSG="claude update did not install a working version (exit ${RC}); the launcher starts $(readlink "$LAUNCHER")"
  fi
else
  MSG="not updated: Prometheus shows no good claude-update run on ${CLAUDE_UPDATE_AFTER} from the last day; the launcher starts ${FOUND}"
fi
# The launcher is final, so a waiting batch can start.
exec 9>&-

echo "status=${STATUS} ${MSG}" >&2
# A failed update is the verdict, not this unit's failure: exiting 1 would also page
# SystemdUnitsFailed.
write_check_textfile claude-update "$SUCCESS" "$(date +%s)" "$DEADLINE_S" || {
  echo "textfile write failed (status=${STATUS})" >&2
  exit 1
}
