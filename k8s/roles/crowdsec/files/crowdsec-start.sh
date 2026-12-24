#!/bin/bash
# Starts CrowdSec on the newest rules it can get, and never needs the internet to start.
#
# Upstream's /docker_start.sh calls the hub and the Central API at every start, and exits 1 when a
# call fails. This script makes those calls first, under a time limit, and then runs
# /docker_start.sh in a state in which it has nothing left to fetch. When the hub fails, the
# container starts on the rules it holds, which on a new pod are the ones baked into the image. It
# then tries each failed call again every minute, and reloads CrowdSec when one succeeds.
#
# Usage: crowdsec_start.sh [--help]
set -euo pipefail

case " $* " in *" --help "* | *" -h "*)
  awk 'NR > 1 { if (!/^#/) exit; sub(/^# ?/, ""); print }' "$0"
  exit 0
  ;;
esac

BAKED=/staging/etc/crowdsec
CONFIG=/etc/crowdsec/config.yaml
CAPI=/etc/crowdsec/online_api_credentials.yaml
JOINED=/etc/crowdsec/central_api_credentials.yaml
JOIN_CONFIG=/tmp/central_api.yaml

# Runs one cscli command against the running config, until this shell's second $end.
cscli_until_end() {
  timeout "$((end > SECONDS ? end - SECONDS : 1))" cscli -c "$CONFIG" "$@"
}

# Installs every rule this container runs, from the index in /etc/crowdsec/hub. It starts from the
# image's own few, because cscli does not upgrade an installed collection whose older version the
# index no longer lists.
install_rules() {
  find /etc/crowdsec -path /etc/crowdsec/hub -prune -o -type l -exec rm {} +
  rsync -a --ignore-existing "$BAKED"/* /etc/crowdsec
  # shellcheck disable=SC2086  # COLLECTIONS and PARSERS are space-separated lists.
  cscli_until_end collections install $COLLECTIONS &&
    cscli_until_end parsers install crowdsecurity/docker-logs crowdsecurity/cri-logs ${PARSERS:-}
}

# Fetches the newest index within $1 seconds, and every rule and data file within $2 in all, or
# leaves the baked rules installed. Only the first call reads the image's own config, which names no
# hub branch: cscli then asks upstream which branch matches its version.
fetch_rules() {
  local end=$((SECONDS + $2))
  timeout "$1" cscli -c "$BAKED/config.yaml" hub update --with-content || return 1
  if install_rules && cscli_until_end hub upgrade; then
    return 0
  fi
  rsync -a --delete "$BAKED/hub/" /etc/crowdsec/hub/
  end=$((SECONDS + 10))
  install_rules
  return 1
}

# Registers the engine with the Central API, once per /etc/crowdsec, and hands CrowdSec the
# credentials once a login works: it exits when it holds credentials and cannot log in. A log
# reader has no engine.
join_central_api() {
  [ "${DISABLE_LOCAL_API:-}" != true ] || return 0
  [ -s "$JOINED" ] || timeout 30 cscli -c "$JOIN_CONFIG" capi register -f "$JOINED" || return 1
  timeout 30 cscli -c "$JOIN_CONFIG" capi status || return 1
  cp "$JOINED" "$CAPI"
}

# Makes the calls that $missing names, both at once, and leaves in it the ones that failed. $1 and
# $2 are the limits of fetch_rules.
go_online() {
  local joining='' failed=''
  case $missing in *central-api*) join_central_api & joining=$! ;; esac
  case $missing in *rules*) fetch_rules "$1" "$2" || failed+=' rules' ;; esac
  [ -z "$joining" ] || wait "$joining" || failed+=' central-api'
  missing=$failed
}

# $$ is this script's process, which becomes `crowdsec` once /docker_start.sh has finished.
# CrowdsecRefreshFailing in loki-homelab's homelab-logs.yaml matches the "still missing" line.
keep_trying() {
  local before
  while [ -n "$missing" ] && sleep 60 && [ -d "/proc/$$" ]; do
    [ "$(cat "/proc/$$/comm")" = crowdsec ] || continue
    before=$missing
    go_online 300 600
    if [ "$missing" != "$before" ]; then
      echo "crowdsec_start: reloading CrowdSec, which was missing:$before"
      kill -HUP "$$"
    fi
    [ -z "$missing" ] || echo "crowdsec_start: still missing:$missing"
  done
}

rsync -a --ignore-existing "$BAKED"/* /etc/crowdsec
chmod 600 /etc/crowdsec/*_credentials.yaml
# /docker_start.sh would link the baked data files, and cscli cannot refresh a file through a link
# into the read-only image.
rsync --times --update /staging/var/lib/crowdsec/data/* /var/lib/crowdsec/data/
# A named branch stops cscli asking upstream for one, and a credentials path stops
# /docker_start.sh registering.
CAPI="$CAPI" yq -i '.cscli.hub_branch = "master" | .api.server.online_client.credentials_path = strenv(CAPI)' "$CONFIG"
: >"$CAPI"
# fetch_rules rewrites the live hub while cscli logs in, and `capi status` reads a hub.
JOINED="$JOINED" yq '.config_paths.hub_dir = "/staging/etc/crowdsec/hub" | .api.server.online_client.credentials_path = strenv(JOINED)' "$CONFIG" >"$JOIN_CONFIG"

# The livenessProbes restart a container that has not logged in to the LAPI about 150 s after its
# start on a node agent, and 180 s on the engine. 120 s leaves 90 s after a slow index, which takes
# the 57 MB of GeoIP files at 0.7 MB/s.
missing=' rules central-api'
go_online 30 120
case $missing in
*rules*) echo "crowdsec_start: starting on the rules it holds, missing:$missing" ;;
*) echo "crowdsec_start: starting on the hub's newest rules${missing:+, missing:$missing}" ;;
esac
if [ -n "$missing" ]; then
  keep_trying &
fi

# /docker_start.sh updates an index older than a day.
touch /etc/crowdsec/hub/.index.json
export NO_HUB_UPGRADE=true
exec /bin/bash /docker_start.sh
