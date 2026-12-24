#!/bin/bash
# Starts CrowdSec on the newest rules it can get, and never needs the internet to start.
#
# Upstream's /docker_start.sh calls the hub and the Central API at every start, and exits 1 when a
# call fails. This script makes those calls first, under a time limit, and then runs
# /docker_start.sh in a state in which it has nothing left to fetch. When a call fails, the
# container starts on the rules it holds, which on a new pod are the ones baked into the image. It
# then tries again each minute, and reloads CrowdSec once every call has succeeded.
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

# Runs one cscli command against the hub, for at most $1 seconds. The image's own config names no
# hub branch, so cscli asks upstream which branch matches its version.
hub() {
  timeout "$1" cscli -c "$BAKED/config.yaml" "${@:2}"
}

# Installs the newest version of every rule this container runs, or leaves a set that loads.
fetch_rules() {
  hub "$1" hub update --with-content || return 1
  # shellcheck disable=SC2086  # COLLECTIONS and PARSERS are space-separated lists.
  if hub "$1" hub upgrade &&
    hub "$1" collections install $COLLECTIONS &&
    { [ -z "${PARSERS:-}" ] || hub "$1" parsers install $PARSERS; }; then
    return 0
  fi
  # The index is newer than some of the rules, and /docker_start.sh would try to fetch the rest.
  rsync -a --delete "$BAKED/hub/" /etc/crowdsec/hub/
  find -L /etc/crowdsec -type l -delete
  return 1
}

# Registers the engine with the Central API, once per /etc/crowdsec. A log reader has no engine.
join_central_api() {
  [ "${DISABLE_LOCAL_API:-}" = true ] || [ -s "$CAPI" ] ||
    timeout "$1" cscli -c "$CONFIG" capi register -f "$CAPI"
}

# Makes both calls at once, so that a start without the internet waits out one time limit.
go_online() {
  local rc=0
  join_central_api "$1" &
  fetch_rules "$1" || rc=1
  wait "$!" || rc=1
  return "$rc"
}

# $$ is this script's process, which becomes `crowdsec` once /docker_start.sh has finished.
keep_trying() {
  while sleep 60 && [ -d "/proc/$$" ]; do
    [ "$(cat "/proc/$$/comm")" = crowdsec ] || continue
    if go_online 300; then
      echo "crowdsec_start: online again, reloading CrowdSec"
      kill -HUP "$$"
      return
    fi
  done
}

rsync -a --ignore-existing "$BAKED"/* /etc/crowdsec
chmod 600 /etc/crowdsec/*_credentials.yaml
# The links /docker_start.sh would make, so that the hub commands find the baked data files.
for file in /staging/var/lib/crowdsec/data/*; do
  [ -e "/var/lib/crowdsec/data/${file##*/}" ] || ln -s "$file" /var/lib/crowdsec/data/
done
# A named branch stops cscli asking upstream for one, and a credentials path stops
# /docker_start.sh registering.
CAPI="$CAPI" yq -i '.cscli.hub_branch = "master" | .api.server.online_client.credentials_path = strenv(CAPI)' "$CONFIG"

if ! go_online 30; then
  echo "crowdsec_start: offline, so CrowdSec starts on the rules it holds"
  keep_trying &
fi

# /docker_start.sh updates an index older than a day.
touch /etc/crowdsec/hub/.index.json
export NO_HUB_UPGRADE=true
exec /bin/bash /docker_start.sh
