#!/usr/bin/env bash
#
# set_device_option.sh — set one Zigbee2MQTT device option over MQTT and confirm it applied.
#
# Usage::
#
#     scripts/z2m/set_device_option.sh <device> <key> <value>
#     scripts/z2m/set_device_option.sh 'Aqara FP300' motion_sensitivity high
#     scripts/z2m/set_device_option.sh 'Aqara FP300' absence_delay_timer 60
#     scripts/z2m/set_device_option.sh --options 'Tap Dial' availability '{"timeout":150}'
#     scripts/z2m/set_device_option.sh --reporting 'Desk Surge Protector Strip' \
#       haElectricalMeasurement.activePower \
#       '{"endpoint":1,"minimum_report_interval":60,"maximum_report_interval":3600,"reportable_change":10}'
#
# The four steps of a device setting, in one place: read
# the broker login, subscribe to the device's state topic, publish
# `{"<key>": <value>}` to `zigbee2mqtt/<device>/set`, and compare the state Z2M republishes
# against what was asked, in each message until one matches or the wait ends. The subscribe starts BEFORE the publish so a fast republish is not
# missed, which subscribing afterwards would risk.
#
# <value> is JSON when it parses as JSON (60, true, {"a":1}) and a string otherwise (high),
# so a number is not sent quoted. To force a string that looks like a number, quote it
# yourself: '"60"'.
#
# --options sets a Z2M per-device option (devices.yaml, such as `availability`) instead of a
# device setting: it publishes `{"id": <device>, "options": {<key>: <value>}}` to
# zigbee2mqtt/bridge/request/device/options and reads <key> from `.data.to` in the bridge's
# reply on zigbee2mqtt/bridge/response/device/options. Z2M answers that itself, so a sleeping
# device does not delay it.
#
# --reporting sets how often the device itself reports one attribute over Zigbee. The
# `throttle` and `debounce` options cannot: they only thin Z2M's MQTT publishes. <key> is
# <cluster>.<attribute>, and <value> an object with `endpoint`, `minimum_report_interval` and
# `maximum_report_interval` (seconds), and optionally `reportable_change` (raw ZCL units). It
# publishes to zigbee2mqtt/bridge/request/device/reporting/configure and confirms that the
# bridge's reply echoes those four fields. A re-pair or a Z2M reconfigure re-runs the
# converter's own reporting setup, which puts the converter's default back.
#
# Exit codes:
#   0   the republished state carries <key> = <value>
#   1   every message that names <key> carries another value — Z2M rejected or coerced it;
#       `kubectl -n homelab logs deploy/zigbee2mqtt --tail=40` names why
#   2   no message names <key> within Z2M_READBACK_TIMEOUT seconds (default 20) — a battery device
#       applies on its next check-in, so this is "unconfirmed", not "rejected"; with --options,
#       no bridge reply, so Z2M or the broker is not answering
#   64  usage, a missing client, or an unreadable broker login
#
# The login is the broker's scoped `mqtt_agent_username`, which may publish only a device
# `/set` or a bridge request and read only device state and bridge replies
# (k8s/roles/mosquitto/builder.py:acl). The claude-code host component renders it into
# /etc/homelab/mqtt-agent.json, readable by the agent user `claude` and the operator `ubuntu`,
# so the script decrypts nothing. A user who cannot read the file gets exit 64.
#
# Environment (each has a default; the tests override them):
#   Z2M_MQTT_HOST         broker address (default: mqtt_k8s_vip from k8s/vars.yml)
#   Z2M_MQTT_LOGIN        JSON file holding the login's username / password
#   Z2M_READBACK_TIMEOUT  seconds to wait for the republished state
#
# Credentials never sit in the command literal; they are read into variables. `-P` is
# visible in `ps` for the instant each client runs — single-user hosts, accepted, and the
# recipe the repo has documented since the Docker days.

set -euo pipefail

usage() {
  echo "usage: $0 [--options | --reporting] <device> <key> <value>" >&2
  exit 64
}

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"
  exit 0
fi

mode="set"
if [[ "${1:-}" == "--options" || "${1:-}" == "--reporting" ]]; then
  mode=${1#--}
  shift
fi

[[ $# -eq 3 ]] || usage
device=$1
key=$2
raw_value=$3
[[ -n "$device" && -n "$key" ]] || usage

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
login_file=${Z2M_MQTT_LOGIN:-/etc/homelab/mqtt-agent.json}
timeout_s=${Z2M_READBACK_TIMEOUT:-20}

if [[ -z "${Z2M_MQTT_HOST:-}" ]]; then
  Z2M_MQTT_HOST=$(sed -n 's/^mqtt_k8s_vip:[[:space:]]*//p' "$repo_root/k8s/vars.yml")
fi
[[ -n "$Z2M_MQTT_HOST" ]] || { echo "set_device_option: no broker address (Z2M_MQTT_HOST unset, mqtt_k8s_vip not in group_vars)" >&2; exit 64; }

for bin in jq mosquitto_pub mosquitto_sub; do
  command -v "$bin" >/dev/null || { echo "set_device_option: $bin not on PATH (mosquitto-clients host package?)" >&2; exit 64; }
done

# A value that parses as JSON is sent as-is; anything else becomes a JSON string.
if value=$(jq -c . <<<"$raw_value" 2>/dev/null) && [[ -n "$value" ]]; then :; else
  value=$(jq -cn --arg v "$raw_value" '$v')
fi
if [[ "$mode" == options ]]; then
  request_topic=zigbee2mqtt/bridge/request/device/options
  reply_topic=zigbee2mqtt/bridge/response/device/options
  payload=$(jq -cn --arg d "$device" --arg k "$key" --argjson v "$value" '{id: $d, options: {($k): $v}}')
  # shellcheck disable=SC2016 # $k and $d are jq variables
  readback='if .status == "error" then .error elif (.data.id // $d) == $d then .data.to[$k] else empty end'
  silent_hint="Z2M or the broker did not answer"
elif [[ "$mode" == reporting ]]; then
  [[ "$key" == ?*.?* ]] || usage
  request_topic=zigbee2mqtt/bridge/request/device/reporting/configure
  reply_topic=zigbee2mqtt/bridge/response/device/reporting/configure
  payload=$(jq -c --arg d "$device" --arg k "$key" \
    '{id: $d, cluster: ($k | split(".")[0]), attribute: ($k | split(".")[1])} + .' <<<"$value") || usage
  # The reply echoes these fields of the request, so they are what the read-back compares.
  value=$(jq -c '{endpoint, minimum_report_interval, maximum_report_interval, reportable_change}' <<<"$value")
  # shellcheck disable=SC2016 # $d is a jq variable
  readback='if .status == "error" then .error elif (.data.id // $d) == $d then .data | {endpoint, minimum_report_interval, maximum_report_interval, reportable_change} else empty end'
  silent_hint="Z2M or the broker did not answer"
else
  request_topic="zigbee2mqtt/$device/set"
  reply_topic="zigbee2mqtt/$device"
  payload=$(jq -cn --arg k "$key" --argjson v "$value" '{($k): $v}')
  # shellcheck disable=SC2016 # $k is a jq variable
  readback='select(has($k)) | .[$k]'
  silent_hint="a battery device applies on its next check-in"
fi

[[ -r "$login_file" ]] || { echo "set_device_option: cannot read the broker login $login_file (the claude-code host package renders it for the users claude and ubuntu)" >&2; exit 64; }
u=$(jq -er .username "$login_file")
p=$(jq -er .password "$login_file")

# Subscribe first, then publish: Z2M republishes the state right after a /set, and a later
# subscriber can miss it. -W ends the wait, so a silent device cannot hang.
exec {replies}< <(exec mosquitto_sub -h "$Z2M_MQTT_HOST" -u "$u" -P "$p" \
  -t "$reply_topic" -W "$timeout_s" 2>/dev/null)
sub_pid=$!
trap 'kill "$sub_pid" 2>/dev/null || true' EXIT
sleep 0.5

mosquitto_pub -h "$Z2M_MQTT_HOST" -u "$u" -P "$p" \
  -t "$request_topic" -m "$payload"

# A device can report a reading, or its old state, before the state that carries the change. So a
# message without the key says nothing, and another value is final only in a bridge reply.
got=""
while IFS= read -r -u "$replies" message; do
  read_value=$(jq -c --arg k "$key" --arg d "$device" "$readback" <<<"$message" 2>/dev/null) || continue
  [[ -n "$read_value" ]] || continue
  got=$read_value
  if jq -en --argjson got "$got" --argjson v "$value" '$got == $v' >/dev/null; then
    echo "set_device_option: zigbee2mqtt/$device $key = $value (confirmed)"
    exit 0
  fi
  [[ "$mode" == set ]] || break
done

if [[ -z "$got" ]]; then
  echo "set_device_option: published $payload to $request_topic but no message on $reply_topic named $key within ${timeout_s}s — unconfirmed ($silent_hint)" >&2
  exit 2
fi

echo "set_device_option: asked $key = $value, Z2M republished $key = $got — rejected or coerced; kubectl -n homelab logs deploy/zigbee2mqtt --tail=40 names why" >&2
exit 1
