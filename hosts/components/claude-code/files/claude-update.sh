#!/usr/bin/env bash
# Update the Claude Code that ~/.local/bin/claude starts, and record whether it worked.
#
# Usage: claude-update [-h|--help]
# homelab-claude-update.timer runs it as the operator every Sunday. Running it by hand as the
# operator is safe and does what the timer does. It runs `claude update` for at most 240 seconds,
# then starts the installed version once. After a failure it points the launcher back at the
# version it found. It logs a `status=<up|down>` line under the claude-update tag and writes
# claude-update.prom for node_exporter's textfile collector (TEXTFILE_DIR, default
# /var/lib/node-exporter-textfile). Prometheus's ClaudeUpdateFailed and ClaudeUpdateNotReporting
# rules page from that file.
#
# Exit 0 = the verdict was written, up or down; 1 = it could not be.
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
# The update and two version checks, each with the 5 seconds `timeout` allows after TERM, end
# inside the unit's 5-minute limit, so a hang still leaves a verdict and the launcher restored.
LIMIT_S=240
VERSION_LIMIT_S=15

LAUNCHER="$HOME/.local/bin/claude"
FOUND=$(readlink "$LAUNCHER")
BEFORE=$(timeout -k 5 "$VERSION_LIMIT_S" "$LAUNCHER" --version </dev/null 2>&1)

OUT=$(timeout -k 5 "$LIMIT_S" "$LAUNCHER" update </dev/null 2>&1)
RC=$?
echo "$OUT"

# Exit 0 alone does not say the version is current, so one of the command's two documented result
# lines has to be there too.
if ((RC == 0)) && grep -qE 'to version [0-9]|is up to date' <<<"$OUT" \
  && AFTER=$(timeout -k 5 "$VERSION_LIMIT_S" "$LAUNCHER" --version </dev/null 2>&1); then
  STATUS=up SUCCESS=1
  MSG="was ${BEFORE}, is ${AFTER}"
else
  STATUS=down SUCCESS=0
  if [[ -n "$FOUND" && "$(readlink "$LAUNCHER")" != "$FOUND" ]]; then
    # Renamed into place, so a batch starting at this moment always finds a launcher.
    ln -sfn "$FOUND" "$LAUNCHER.restore" && mv -T "$LAUNCHER.restore" "$LAUNCHER"
  fi
  MSG="claude update did not install a working version (exit ${RC}); the launcher starts $(readlink "$LAUNCHER")"
fi

echo "status=${STATUS} ${MSG}" >&2
# A failed update is the verdict, not this unit's failure: exiting 1 would also page
# SystemdUnitsFailed.
write_check_textfile claude-update "$SUCCESS" "$(date +%s)" "$DEADLINE_S" || {
  echo "textfile write failed (status=${STATUS})" >&2
  exit 1
}
