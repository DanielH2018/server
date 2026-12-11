#!/usr/bin/env bash
# Usage: drop-redraw <command> [args...]
#
# Runs its arguments with stdout and stderr passed through a filter that discards the status
# block `claude rc` (Remote Control) redraws once a second, one pattern per shape below. The
# event lines, such as `[13:03:40] Session completed` and `removed worktree`, share the stream
# and the cursor escapes but match none of these patterns, so the journal still stores them.
#
# DECIDED: a filter, not LogRateLimitBurst=. journald's rate limit counts every line of the
# unit alike, so a limit the redraw exceeds has spent its budget before an event arrives.
#
# The `exec "$@"` keeps the command as the unit's main process, so its exit status still
# reaches Restart= and OnFailure=. The filter reads EOF and exits when the command does.
set -euo pipefail

# Only the first argument: a later --help belongs to the wrapped command.
case "${1:-}" in
  -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
esac

# A stop sends SIGTERM to the whole cgroup; grep ignores it and exits at EOF, after claude's
# shutdown lines. TimeoutStopSec= still ends a grep that hangs.
exec > >(trap '' TERM; LC_ALL=C exec grep --text --line-buffered --invert-match --extended-regexp \
  -e '· (Connected|Ready|Connecting) · ' \
  -e 'Capacity: .* New sessions will be created' \
  -e '8;;https://claude\.ai/code/session_.*\?from=cli' \
  -e ' the Claude mobile app or https://claude\.ai/code\?environment=' \
  -e 'Or ask Claude to work in this folder from your projects' \
  -e 'space to show QR code') 2>&1
exec "$@"
