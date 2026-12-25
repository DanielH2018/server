#!/usr/bin/env bash
#
# run_as_cron.sh — run a command in the environment cron actually gives it.
#
# Cron's environment is far smaller than an interactive shell's, and a job that misses something
# there often returns nothing and exits 0. Three differences cause that:
#
#   1. PATH is /usr/bin:/bin, so /usr/local/bin, where kubectl lives, is not on it.
#   2. KUBECONFIG is unset, so kubectl reads a root-owned default and lists nothing.
#   3. The shell is /bin/sh, which word-splits an unquoted expansion where zsh does not.
#
# This wrapper reproduces all three, so a script can be exercised before it ships.
#
# Usage:
#   scripts/dev/run_as_cron.sh [--expect-output] -- <command> [args...]
#
#   --expect-output   Fail if the command exits 0 having written nothing to stdout.
#                     This is the signature of the whole class: a job that reports
#                     "nothing there" while exiting clean. Pass it for any command whose
#                     job is to FIND something (list workloads, count volumes, resolve a
#                     tool); omit it for a command whose success is genuinely silent.
#
# Exit codes:
#   the command's own exit code, or 66 for an --expect-output violation (a silent
#   empty success), chosen to be distinguishable from anything the command returns.
#
set -euo pipefail

readonly EMPTY_SUCCESS_EXIT=66

usage() {
    awk 'NR>2 && /^#/ {sub(/^# ?/, ""); print; next} NR>2 {exit}' "$0"
    exit "${1:-0}"
}

expect_output=0
while [ $# -gt 0 ]; do
    case "$1" in
        --expect-output) expect_output=1; shift ;;
        -h|--help)       usage 0 ;;
        --)              shift; break ;;
        -*)              echo "run_as_cron.sh: unknown option '$1'" >&2; usage 2 ;;
        *)               break ;;
    esac
done

if [ $# -eq 0 ]; then
    echo "run_as_cron.sh: no command given" >&2
    usage 2
fi

# The environment cron supplies. `env -i` clears everything first, so anything not named here is
# absent. HOME and LOGNAME are set because cron sets them; PATH is cron's, not the shell's.
#
# DECIDED: /bin/sh, not bash, because cron uses sh and it word-splits where zsh does not.
stdout_file="$(mktemp)"
trap 'rm -f "$stdout_file"' EXIT

# DECIDED: the command runs through `sh -c`, not `exec "$@"`, because cron hands a crontab line to
# /bin/sh whole. One argument is taken as that shell line verbatim; several are quoted into one.
if [ $# -eq 1 ]; then
    cmdline="$1"
else
    cmdline="$(printf '%q ' "$@")"
fi

# DECIDED: a plain redirect into a file, then cat — NOT `tee` via process substitution, which can
# still be flushing when the -s emptiness test below reads the file. stderr stays on stderr so a
# warning is not mistaken for output.
set +e
env -i \
    HOME="${HOME:-$(getent passwd "$(id -u)" | cut -d: -f6)}" \
    LOGNAME="${LOGNAME:-$(id -un)}" \
    USER="${USER:-$(id -un)}" \
    SHELL=/bin/sh \
    PATH=/usr/bin:/bin \
    /bin/sh -c "$cmdline" \
    > "$stdout_file"
rc=$?
set -e
cat "$stdout_file"

if [ "$rc" -ne 0 ]; then
    echo "run_as_cron.sh: command exited $rc under the cron environment" >&2
    exit "$rc"
fi

if [ "$expect_output" -eq 1 ] && [ ! -s "$stdout_file" ]; then
    cat >&2 <<'MSG'
run_as_cron.sh: the command exited 0 and wrote nothing to stdout.

Under --expect-output that is a FAILURE, not a pass. It is the exact signature of the
cron-environment class: the tool was unfindable or the config unreadable, the job
reported "nothing there", and it exited clean. Resolve the tool and the kubeconfig in
the script rather than trusting the environment — check the kubeconfig is READABLE, not
merely present, pass it as an explicit --kubeconfig, and treat a missing tool or config
as a fault that exits non-zero without overwriting prior good output.

scripts/lib/kubectl.py's find_tool() / find_kubeconfig() / MissingKubectl are the worked
example in this repo.
MSG
    exit "$EMPTY_SUCCESS_EXIT"
fi
