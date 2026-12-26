#!/usr/bin/env bash
# List the files a pull request changes, and say whether its scoped CI run can be trusted.
#
# Every scoped job in .github/workflows/ci.yml calls this from its `id: changed` step, then
# makes its own decision from what it writes. flux-deletion-drill.yml's scope step uses only the
# fetch.
#
# Inputs, from the environment:
#   BASE_REF          the PR's base branch (github.base_ref)
#   FETCH_TOKEN       a contents:read token (github.token)
#   RUNNER_TEMP       where the output files go
#   FULL_SWEEP_PATHS  optional; newline-separated paths whose change forces a full sweep
#
# Outputs, in $RUNNER_TEMP:
#   changed.txt       paths the PR adds or modifies, deletions excluded
#   deleted.txt       paths the PR deletes
#   full_sweep.txt    one line saying why the scoped list cannot be trusted; EMPTY when it can
#
# A deletion forces the full sweep, because a PR that only deletes files yields an EMPTY changed
# list. A change to a FULL_SWEEP_PATHS entry forces it too: that file changes what a hook CHECKS
# rather than being a file it checks.
#
# It runs in the current directory's repository, which on the runner is the checkout of the
# PR's merge ref.
set -euo pipefail

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"
  exit 0
fi

: "${BASE_REF:?BASE_REF is unset}"
: "${FETCH_TOKEN:?FETCH_TOKEN is unset}"
: "${RUNNER_TEMP:?RUNNER_TEMP is unset}"

# No --depth: a shallow fetch would hide the merge base the three-dot diff needs.
# The checkout runs with persist-credentials: false, so the token rides in a one-shot header and
# nothing is written to .git/config.
git -c "http.https://github.com/.extraheader=AUTHORIZATION: basic $(printf 'x-access-token:%s' "$FETCH_TOKEN" | base64 -w0)" \
  fetch --no-tags origin "$BASE_REF"

# --no-renames reports a rename as D + A, so the D trips the full-sweep rule.
base="origin/$BASE_REF...HEAD"
git diff --name-only --no-renames --diff-filter=D "$base" > "$RUNNER_TEMP/deleted.txt"
# Drop deletions: passing a nonexistent path to a hook is a hook error.
git diff --name-only --no-renames --diff-filter=d "$base" > "$RUNNER_TEMP/changed.txt"

# `-x` so `prek.toml` cannot match `docs/prek.toml.md`; the blank-line filter stops an empty pattern
# that matches everything.
printf '%s\n' "${FULL_SWEEP_PATHS:-}" | { grep -v '^$' || [ $? -eq 1 ]; } > "$RUNNER_TEMP/triggers.txt"
grep -Fx -f "$RUNNER_TEMP/triggers.txt" "$RUNNER_TEMP/changed.txt" > "$RUNNER_TEMP/triggered.txt" || [ $? -eq 1 ]

if [ -s "$RUNNER_TEMP/deleted.txt" ]; then
  echo "PR deletes $(wc -l < "$RUNNER_TEMP/deleted.txt") file(s)" > "$RUNNER_TEMP/full_sweep.txt"
elif [ -s "$RUNNER_TEMP/triggered.txt" ]; then
  echo "PR changes a full-sweep path ($(paste -sd ' ' "$RUNNER_TEMP/triggered.txt"))" > "$RUNNER_TEMP/full_sweep.txt"
else
  : > "$RUNNER_TEMP/full_sweep.txt"
fi
