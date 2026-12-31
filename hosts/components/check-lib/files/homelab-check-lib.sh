#!/usr/bin/env bash
# Shared host-check helpers for every host's checks. The check-lib component ships it as
# /usr/lib/homelab/homelab-check-lib.sh; sourced, not executed directly.
#
# Consumers source it with `|| exit 1`, so a host that misses it fails its check loudly instead of
# reporting green. The files it writes follow the producer metric contract
# (docs/monitoring/alerting/alert-plane-rules.md).
#
# A check logs to stderr, never through `logger`: journald often cannot tie a short-lived `logger`
# process to its unit, so `journalctl -u` loses the line. The unit's stream keeps stderr under its
# SyslogIdentifier, and its SyslogLevel=notice keeps it past journald's MaxLevelStore=notice.

# The sourcing script's own arguments, for recheck_if_down's second run.
CHECK_ARGS=("$@")

# Take a check's reading a second time before a down verdict leaves the script.
#
# Call it once the verdict is known and before the first thing that reports it: the textfile write
# and any /fail ping. On `up` it returns. On the first `down` it waits HOMELAB_RECHECK_S seconds
# (60 unless set), runs the whole script again as a child and exits with the child's code, so the
# second run alone reports. The child's own call returns, so a lasting fault is reported one wait
# later. The script must be safe to run twice, and must have released any lock it holds.
# Arguments: the verdict, `up` or `1`, `down` or `0`.
recheck_if_down() {
  case "$1" in up | 1) return 0 ;; esac
  [ -z "${HOMELAB_RECHECK:-}" ] || return 0
  echo "first reading down; reading again in ${HOMELAB_RECHECK_S:-60}s" >&2
  sleep "${HOMELAB_RECHECK_S:-60}"
  HOMELAB_RECHECK=1 "$BASH" "$0" "${CHECK_ARGS[@]}"
  exit $?
}

# Fails OPEN: an unreadable /proc/uptime returns non-zero, so the caller runs its check.
boot_grace_active() {
  local grace="$1" up
  up=$(cut -d. -f1 </proc/uptime 2>/dev/null) || return 1
  [ -n "$up" ] || return 1
  [ "$up" -lt "$grace" ] || return 1
  echo "boot grace: uptime ${up}s < ${grace}s — skipped, dead-man grace covers it" >&2
  return 0
}

# No URL at all returns true, because a gate that cannot probe must report a fault, not suppress
# one.
wan_reachable() {
  [ "$#" -gt 0 ] || return 0
  local url
  for url in "$@"; do
    curl -fs --max-time 5 -o /dev/null "$url" 2>/dev/null && return 0
  done
  echo "WAN probe: no endpoint answered ($*)" >&2
  return 1
}

# REACHOUT_STATUS is `down` when the WAN answers (the source refused: a real fault), `up` when no
# endpoint answers (the WAN check owns that page); REACHOUT_NOTE is empty on `down`.
reachout_verdict() {
  # shellcheck disable=SC2034  # read by the sourcing script, not by this file
  REACHOUT_STATUS=down
  # shellcheck disable=SC2034  # read by the sourcing script, not by this file
  REACHOUT_NOTE=""
  if ! wan_reachable "$@"; then
    # shellcheck disable=SC2034  # read by the sourcing script, not by this file
    REACHOUT_STATUS=up
    # shellcheck disable=SC2034  # read by the sourcing script, not by this file
    REACHOUT_NOTE="skipped: WAN unreachable — "
  fi
}

# For a check no host package lists, so the caller gives its deadline; a listed one goes through
# write_listed_check or finish_check.
# Duration is CHECK_DURATION_S when set, else $SECONDS (run time since the sourcing script began).
# A down verdict also writes one homelab_check_detail series per word of CHECK_CAUSES, which the
# check's alert prints. A word is a fixed one from the script, never free text or a file name.
# Lines given after the deadline follow, each with its own HELP and TYPE.
# Writes via mktemp then one mv; chmod 0644 because the collector reads as an unprivileged uid.
# A writer that cannot create a file in the directory, such as the agent user, rewrites in place
# a `$check.prom` it can write, which its host package pre-creates for it.
write_check_textfile() {
  local check="$1" success="$2" ts="$3" deadline="$4" duration="${CHECK_DURATION_S:-$SECONDS}" dir tmp out
  local causes=()
  shift 4
  [ "$success" != 0 ] || read -ra causes <<<"${CHECK_CAUSES:-}"
  dir=${TEXTFILE_DIR:-/var/lib/node-exporter-textfile}
  if tmp=$(mktemp "$dir/$check.prom.XXXXXX" 2>/dev/null); then
    out=$tmp
  else
    [ -f "$dir/$check.prom" ] && [ -w "$dir/$check.prom" ] || return 1
    tmp=""
    out=$dir/$check.prom
  fi
  {
    echo "# HELP homelab_check_success 1 when the check's last verdict was up, 0 when down."
    echo "# TYPE homelab_check_success gauge"
    echo "homelab_check_success{check=\"$check\"} $success"
    echo "# HELP homelab_check_last_run_timestamp_seconds Unix time the check's last verdict was taken."
    echo "# TYPE homelab_check_last_run_timestamp_seconds gauge"
    echo "homelab_check_last_run_timestamp_seconds{check=\"$check\"} $ts"
    echo "# HELP homelab_check_deadline_seconds Longest legitimate gap between two of the check's writes."
    echo "# TYPE homelab_check_deadline_seconds gauge"
    echo "homelab_check_deadline_seconds{check=\"$check\"} $deadline"
    echo "# HELP homelab_check_duration_seconds Seconds the check's run took to reach its verdict."
    echo "# TYPE homelab_check_duration_seconds gauge"
    echo "homelab_check_duration_seconds{check=\"$check\"} $duration"
    if [ "${#causes[@]}" -gt 0 ]; then
      echo "# HELP homelab_check_detail 1 for each problem class the check's last down verdict named."
      echo "# TYPE homelab_check_detail gauge"
      printf "homelab_check_detail{check=\"$check\",detail=\"%s\"} 1\n" "${causes[@]}"
    fi
    [ "$#" -eq 0 ] || printf '%s\n' "$@"
  } >"$out" || {
    [ -z "$tmp" ] || rm -f "$tmp"
    return 1
  }
  [ -n "$tmp" ] || return 0
  if ! { chmod 0644 "$tmp" && mv "$tmp" "$dir/$check.prom"; }; then
    rm -f "$tmp"
    return 1
  fi
}

# write_check_textfile for a check the host package lists, with the deadline the installed list
# holds for it. A check the list does not hold, or an unreadable list, writes nothing.
write_listed_check() {
  local check="$1" success="$2" ts="$3" series value deadline=""
  local list="${CHECK_LIST:-/var/lib/node-exporter-textfile/homelab-expected-checks.prom}"
  shift 3
  while read -r series value; do
    [[ $series != "homelab_check_expected_deadline_seconds{check=\"$check\","* ]] || deadline=$value
  done 2>/dev/null <"$list" || :
  if ! [[ $deadline =~ ^[0-9]+$ ]]; then
    echo "no deadline for check $check in $list: textfile not written" >&2
    return 1
  fi
  write_check_textfile "$check" "$success" "$ts" "$deadline" "$@"
}

# A listed check's last step: recheck_if_down unless CHECK_ONCE is set, then write_listed_check with
# the time CHECK_TS, or now. A failed write logs CHECK_FAIL_MSG and returns 1.
# Arguments: the check, the verdict (`up` or `1`, `down` or `0`), then any metric lines.
finish_check() {
  local check="$1" success=0
  case "$2" in up | 1) success=1 ;; esac
  shift 2
  [ -n "${CHECK_ONCE:-}" ] || recheck_if_down "$success"
  write_listed_check "$check" "$success" "${CHECK_TS:-$(date +%s)}" "$@" || {
    echo "${CHECK_FAIL_MSG:-textfile write failed}" >&2
    return 1
  }
}
