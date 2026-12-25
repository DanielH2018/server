#!/usr/bin/env bash
# Wake the k3s nodes from daniel-pi once mains is back after a power-loss shutdown.
# Shipped by homelab-daniel-pi (hosts/components/pi-power-wake); edits are overwritten.
#
# Usage: pi-power-wake hold      stop all waking, before planned power work
#        pi-power-wake release   allow waking again
#        pi-power-wake status    print the hold, the signal device and each host's record
#        pi-power-wake watch <signal-ip> <lan-subnet> <host>=<ip>...
#
# `watch` is one tick. homelab-pi-power-wake.timer runs it every minute. It pings the signal, a
# device that has no battery behind it. A host that goes down 4 to 30 minutes after the signal
# did was shut down by the UPS, and `watch` records that outage. Once the signal has answered for
# 5 minutes, it sends wake packets to each recorded host that is still down: at most two wakes per
# outage, 10 minutes apart. A record older than a day wakes nothing. The record is closed once
# the host has been up for 15 minutes. A host that still answers after those 5 minutes rode the
# outage out, so a later power-off is not the UPS's.
#
# Each host's record is /var/lib/pi-power-wake/<host>.state, on the SD card, and is written only
# when it changes. The tick counters are in /run, so a reboot or a missed tick starts them again.
# The metrics are in pi-power-wake.prom, which CheckFailed, CheckNotReporting and PiPowerWakeHeld read.
# Exits 1 when a record cannot be written or a packet cannot be sent, and 2 on bad usage.
set -uo pipefail

ROOT=${PI_POWER_WAKE_ROOT:-}
STATE_DIR=$ROOT/var/lib/pi-power-wake
HOLD_FILE=$STATE_DIR/do-not-wake
TICK_FILE=$ROOT/run/pi-power-wake/ticks

CHECK=pi-power-wake
# 2 x the 300s write period + 300s; a test pins the rule's literals to it.
DEADLINE_S=900
WRITE_EVERY_S=300

MAX_TICK_GAP_S=180
# Four ticks less half a tick, because the timer can fire a few seconds early.
OUTAGE_MIN_S=210
OUTAGE_MAX_S=1800
SIGNAL_STABLE_S=300
MAX_WAKES=2
WAKE_SPACING_S=600
RECOVERED_S=900
RECORD_MAX_AGE_S=86400
SIGNAL_LOST_S=86400

NUMBER='(0|[1-9][0-9]{0,11})'
MAC='([0-9a-f]{2}:){5}[0-9a-f]{2}'
RECORD="^macs=($MAC(,$MAC){0,3})? outage=$NUMBER wakes=$NUMBER tried=$NUMBER woken=$NUMBER\$"

declare -A TICKS=() NOTES=()
WRITTEN_METRICS=""
HEALTHY=1
FAILED=0

usage() { awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; }

# The `<4>` marks a journal warning, which homelab-pi-journal-warnings copies to Loki.
warn() { echo "<4>$*" >&2; }

# Warns once per new message about a subject, not once per tick.
note() {
  [[ "${NOTES[$1]:-}" == "$2" ]] || warn "$1: $2"
  NOTES[$1]=$2
}

# Notes why a host stays off, or would after an outage, and fails the check that PiPowerWakeFailed reads.
stranded() {
  note "$1" "$2"
  HEALTHY=0
}

# One lost ping is not a silent host: a host that misses the first gets three more.
answers() {
  ping -q -c 1 -W 2 "$1" >/dev/null 2>&1 || ping -q -c 3 -i 0.5 -W 2 "$1" >/dev/null 2>&1
}

# Sets the record's fields: macs, outage, wakes, tried (the last attempt) and woken (the last
# attempt whose packets left). A missing or malformed record reads as no outage.
load_record() {
  local line=""
  macs="" outage=0 wakes=0 tried=0 woken=0
  { read -r line <"$STATE_DIR/$1.state"; } 2>/dev/null
  if [[ "$line" =~ $RECORD ]]; then
    read -r macs outage wakes tried woken <<<"$line"
    macs=${macs#*=} outage=${outage#*=} wakes=${wakes#*=} tried=${tried#*=} woken=${woken#*=}
  fi
}

save_record() {
  local file=$STATE_DIR/$1.state
  if echo "macs=$macs outage=$outage wakes=$wakes tried=$tried woken=$woken" >"$file.tmp" \
    && sync "$file.tmp" && mv "$file.tmp" "$file"; then
    return 0
  fi
  warn "$1: cannot write $file"
  HEALTHY=0 FAILED=1
  return 1
}

load_ticks() {
  local key value
  [[ -r "$TICK_FILE" ]] || return 0
  while IFS='=' read -r key value; do
    case "$key" in
      note.*) NOTES[${key#note.}]=$value ;;
      written_metrics) WRITTEN_METRICS=$value ;;
      ?*) [[ "$value" =~ ^$NUMBER$ ]] && TICKS[$key]=$value ;;
    esac
  done <"$TICK_FILE"
}

save_ticks() {
  local key
  {
    for key in "${!TICKS[@]}"; do echo "$key=${TICKS[$key]}"; done
    for key in "${!NOTES[@]}"; do echo "note.$key=${NOTES[$key]}"; done
    echo "written_metrics=$WRITTEN_METRICS"
  } >"$TICK_FILE.tmp" && mv "$TICK_FILE.tmp" "$TICK_FILE"
}

# Only an observed up-to-down change dates the signal's silence. A signal that is already silent
# on the first tick, or after a gap, dates nothing, so it can start no outage.
watch_signal() {
  if answers "$1"; then
    unset "TICKS[signal_down]"
    : "${TICKS[signal_up]:=$NOW}"
    TICKS[signal_seen]=$NOW
  elif [[ -n "${TICKS[signal_up]:-}" ]]; then
    unset "TICKS[signal_up]"
    TICKS[signal_down]=$NOW
  fi
  : "${TICKS[signal_seen]:=$NOW}"
}

forget_runs() { unset "TICKS[$1.up]" "TICKS[$1.down]" "TICKS[$1.armed]"; }

# Pings the host and moves its record. `armed` holds the time the signal went silent. It is set
# only on a tick where the host still answers, OUTAGE_MIN_S or more later.
watch_host() {
  local host=$1 ip=$2 silent=0 first
  local down=${TICKS[signal_down]:-} armed=${TICKS[$1.armed]:-}
  [[ -z "$down" ]] || silent=$((NOW - down))
  ((silent >= OUTAGE_MIN_S && silent <= OUTAGE_MAX_S)) || down=""
  if [[ -z "$down$armed" ]] && ((outage == 0)); then
    forget_runs "$host"
    return
  fi
  if answers "$ip"; then
    unset "TICKS[$host.down]"
    : "${TICKS[$host.up]:=$NOW}"
    if [[ -n "$down" ]]; then
      TICKS[$host.armed]=$down
    elif ((NOW - ${armed:-0} > OUTAGE_MAX_S || NOW - ${TICKS[signal_up]:-$NOW} >= SIGNAL_STABLE_S)); then
      unset "TICKS[$host.armed]"
    fi
    if ((outage > 0 && NOW - ${TICKS[$host.up]} >= RECOVERED_S)); then
      outage=0 wakes=0
      save_record "$host" && note "$host" "up again, outage closed"
    fi
    return
  fi
  unset "TICKS[$host.up]"
  : "${TICKS[$host.down]:=$NOW}"
  first=${TICKS[$host.down]}
  [[ -n "$armed" ]] || return
  if ((first - armed > OUTAGE_MAX_S)); then
    unset "TICKS[$host.armed]"
  elif ((first < NOW)); then
    outage=$(date +%s) wakes=0 tried=$woken
    save_record "$host" || return
    unset "TICKS[$host.armed]"
    note "$host" "went down $(((first - armed) / 60)) minutes after mains, outage recorded"
  fi
}

wake_if_due() {
  local host=$1 epoch down=${TICKS[$1.down]:-$NOW} up=${TICKS[signal_up]:-$NOW}
  ((outage > 0 && down < NOW && NOW - up >= SIGNAL_STABLE_S)) || return
  if [[ -e "$HOLD_FILE" ]]; then
    note "$host" "mains is back, not woken: $HOLD_FILE exists"
    return
  fi
  # The board has no battery clock, so the record's age is unknown until NTP answers.
  if [[ ! -e "$ROOT/run/systemd/timesync/synchronized" ]]; then
    stranded "$host" "mains is back, not woken yet: the clock is not set"
    return
  fi
  epoch=$(date +%s)
  if ((epoch < outage || epoch - outage > RECORD_MAX_AGE_S)); then
    stranded "$host" "not woken: the outage record is stale"
    return
  fi
  ((tried == woken)) || HEALTHY=0
  ((epoch - tried >= WAKE_SPACING_S)) || return
  if ((wakes >= MAX_WAKES)); then
    stranded "$host" "still down after $wakes wakes: press its power button"
    return
  fi
  if [[ -z "$macs" ]]; then
    stranded "$host" "mains is back, not woken: no address is known"
    return
  fi
  # Counted before it is sent, so a tick that dies in between cannot lead to a third.
  wakes=$((wakes + 1)) tried=$epoch
  save_record "$host" || return
  # shellcheck disable=SC2086  # one argument per address
  if "$ROOT/usr/lib/homelab/pi-wake-packet" "$SUBNET" ${macs//,/ }; then
    woken=$epoch
    save_record "$host"
    note "$host" "mains is back, sent wake $wakes of $MAX_WAKES"
  else
    stranded "$host" "wake $wakes of $MAX_WAKES could not be sent"
    FAILED=1
  fi
}

# Sets REPLY to the address the neighbour table holds for an IP. Flag 0x0 is an unresolved entry.
neighbour() {
  local ip flags mac
  while read -r ip _ flags mac _; do
    [[ "$ip" == "$1" && "$flags" != 0x0 && "$mac" =~ ^$MAC$ ]] || continue
    REPLY=$mac
    return 0
  done <"$ROOT/proc/net/arp"
  return 1
}

# Keeps the last four addresses seen for a host. Its wired and Wi-Fi cards both answer ARP for
# its one IP, the table holds whichever answered first, and only the wired card wakes the host.
learn_address() {
  # A ping makes the kernel resolve an address the table does not hold.
  if ! neighbour "$2" && ! { answers "$2" && neighbour "$2"; }; then return; fi
  if [[ ",$macs," == *",$REPLY,"* ]]; then return; fi
  local known=$macs
  macs=$REPLY${macs:+,$macs}
  macs=${macs:0:71}
  save_record "$1" || macs=$known
}

watch() {
  local signal=$1 pair host held=0 due=0 signal_up=0 metrics
  local -a known=() last=()
  SUBNET=$2
  shift 2
  read -r NOW _ <"$ROOT/proc/uptime"
  NOW=${NOW%%.*}
  load_ticks
  if ((NOW - ${TICKS[tick]:-0} > MAX_TICK_GAP_S)); then
    unset "TICKS[signal_up]" "TICKS[signal_down]"
    for pair in "$@"; do forget_runs "${pair%%=*}"; done
  fi
  TICKS[tick]=$NOW
  if [[ -z "${TICKS[written]:-}" ]] || ((NOW - TICKS[written] >= WRITE_EVERY_S)); then due=1; fi

  watch_signal "$signal"
  for pair in "$@"; do
    host=${pair%%=*}
    load_record "$host"
    watch_host "$host" "${pair#*=}"
    wake_if_due "$host"
    ((due == 0)) || learn_address "$host" "${pair#*=}"
    # `status` lists the hosts that have a record, so an unknown address needs one too.
    [[ -e "$STATE_DIR/$host.state" ]] || save_record "$host"
    known+=("homelab_power_wake_address_known{host=\"$host\"} $([[ -n "$macs" ]] && echo 1 || echo 0)")
    last+=("homelab_power_wake_last_timestamp_seconds{host=\"$host\"} $woken")
    [[ -n "$macs" ]] || HEALTHY=0
  done

  [[ -z "${TICKS[signal_up]:-}" ]] || signal_up=1
  if ((NOW - TICKS[signal_seen] >= SIGNAL_LOST_S)); then
    stranded signal "$signal has not answered for a day, so no outage can be seen"
  else
    unset "NOTES[signal]"
  fi
  [[ ! -e "$HOLD_FILE" ]] || held=$(stat -c %Y "$HOLD_FILE")
  metrics="$HEALTHY $held ${known[*]} ${last[*]}"
  if ((due)) || [[ "$metrics" != "$WRITTEN_METRICS" ]]; then
    TICKS[written]=$NOW WRITTEN_METRICS=$metrics
    write_check_textfile "$CHECK" "$HEALTHY" "$(date +%s)" "$DEADLINE_S" \
      "# HELP homelab_power_wake_held_since_timestamp_seconds Unix time the do-not-wake file was set, 0 when there is none." \
      "# TYPE homelab_power_wake_held_since_timestamp_seconds gauge" \
      "homelab_power_wake_held_since_timestamp_seconds $held" \
      "# HELP homelab_power_wake_signal_up 1 when the device that shows mains answered." \
      "# TYPE homelab_power_wake_signal_up gauge" \
      "homelab_power_wake_signal_up $signal_up" \
      "# HELP homelab_power_wake_address_known 1 when a hardware address is held for the host." \
      "# TYPE homelab_power_wake_address_known gauge" "${known[@]}" \
      "# HELP homelab_power_wake_last_timestamp_seconds Unix time of the last wake sent to the host, 0 for none." \
      "# TYPE homelab_power_wake_last_timestamp_seconds gauge" "${last[@]}" \
      || { warn "textfile write failed"; FAILED=1; }
  fi
  save_ticks || FAILED=1
  return "$FAILED"
}

status() {
  local file host outage_text="no outage" woken_text=never
  if [[ -e "$HOLD_FILE" ]]; then
    echo "held since $(date -Is -r "$HOLD_FILE"): no host is woken until 'pi-power-wake release'"
  else
    echo "not held"
  fi
  load_ticks
  if [[ -n "${TICKS[signal_up]:-}" ]]; then
    echo "signal device: answering"
  else
    echo "signal device: silent"
  fi
  for file in "$STATE_DIR"/*.state; do
    [[ -e "$file" ]] || continue
    host=${file##*/} host=${host%.state}
    load_record "$host"
    outage_text="no outage" woken_text=never
    ((outage == 0)) || outage_text="outage recorded $(date -Is -d "@$outage"), $wakes of $MAX_WAKES wakes tried"
    ((woken == 0)) || woken_text=$(date -Is -d "@$woken")
    echo "$host: address $([[ -n "$macs" ]] && echo known || echo unknown), $outage_text, last wake $woken_text"
  done
}

case "${1:-}" in
  -h | --help) usage ;;
  hold) mkdir -p "$STATE_DIR" && touch "$HOLD_FILE" && status ;;
  release) rm -f "$HOLD_FILE" && status ;;
  status) status ;;
  watch)
    if [[ $# -lt 4 ]]; then
      usage >&2
      exit 2
    fi
    # shellcheck source=/dev/null
    source "$ROOT/usr/lib/homelab/homelab-check-lib.sh" || exit 1
    shift
    watch "$@"
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
