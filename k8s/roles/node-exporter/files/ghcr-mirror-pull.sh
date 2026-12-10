#!/bin/sh
# Whether this node's ghcr.io mirror endpoint serves nut's manifest, written as a node_exporter
# textfile check file.
#
# containerd tries zot first and then ghcr.io itself, so a mirror
# that a NetworkPolicy grant, a bad endpoint or a crash loop has broken stays invisible while
# the WAN is up. The first thing to notice would be nut's cold start in a WAN outage, the case
# the mirror exists for. This check GETs nut's manifest through the same endpoint containerd
# names in registries.yaml, and from the host network namespace, so the request arrives at the
# mirror's fence SNAT'd to the node grant exactly as containerd's pulls do.
#
# It runs as the `ghcr-mirror-pull` sidecar of the node-exporter DaemonSet, which is
# hostNetwork, and whose template inlines this file. nut's role renders the tag to GET into the
# `nut-ghcr-mirror-probe` ConfigMap, because only nut's render sees nut's content tag. The
# sidecar mounts it as a directory and reads it on every write, so a new tag reaches the check
# within the kubelet's ConfigMap sync without a roll. A missing file is a down verdict, never a
# skipped write. The file follows the check-file half of M3's producer metric contract
# (docs/archive/monitoring/m3-textfile-timer.md).
#
# A second GET fetches the same manifest by the digest the first returned, in the shape
# containerd's pulls take: one Accept line per manifest type, the type the mirror served last.
# A mirror or relay that honours only the first Accept line answers it 404. containerd falls
# back to the upstream past that 404, so only this request turns such a mirror red.
#
# The `dockerhub-mirror-pull` sidecar runs this same script against the docker.io mirror.
# It sets CHECK, and names a fixed REPOSITORY and REFERENCE in place of TARGET_DIR's
# files: the exporter's own image by digest. A digest GET is served from the mirror's store once
# cached, so the check spends none of Docker Hub's anonymous pull limit, where a tag GET would.
#
# Environment:
#   NODE_NAME       this node's name (the downward API's spec.nodeName)
#   REGISTRY_NODE   the node that runs the mirror, which reaches it on the loopback hostPort
#   LOCAL_ENDPOINT  the mirror endpoint on REGISTRY_NODE
#   REMOTE_ENDPOINT the mirror endpoint on every other node, the pinned ClusterIP
# Optional: LOCAL_PREFIX and REMOTE_PREFIX, prepended to the repository at that endpoint, with
# its trailing slash: zot serves each upstream under a prefix, which containerd's registries.yaml
# `rewrite` adds for its own pulls.
# Optional: CHECK (the check's name and file name, default ghcr-mirror-pull), REPOSITORY and
# REFERENCE (a tag or digest; when REPOSITORY is set, TARGET_DIR is not read), TARGET_DIR
# (default /ghcr-mirror-probe), TEXTFILE_DIR (default /ghcr-mirror-textfile), INTERVAL_S
# (default 600), TIMEOUT_S (default 30) and ONCE (set to 1 to write one file and exit, for the
# test).
# POSIX sh, because the image's shell is busybox ash, and its wget is busybox's.
set -u

for arg in "$@"; do
  case "$arg" in
    -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
  esac
done

TARGET_DIR=${TARGET_DIR:-/ghcr-mirror-probe}
TEXTFILE_DIR=${TEXTFILE_DIR:-/ghcr-mirror-textfile}
INTERVAL_S=${INTERVAL_S:-600}
TIMEOUT_S=${TIMEOUT_S:-30}
ONCE=${ONCE:-0}
CHECK=${CHECK:-ghcr-mirror-pull}
# Five intervals; the Ghcr/Dockerhub MirrorPullNotReporting rules carry it as a literal, pinned by
# tests.
DEADLINE_S=$((INTERVAL_S * 5))
# Every manifest type a registry can store, so a served reference never answers 404 for its type.
TYPES="application/vnd.oci.image.index.v1+json application/vnd.oci.image.manifest.v1+json application/vnd.docker.distribution.manifest.list.v2+json application/vnd.docker.distribution.manifest.v2+json"
# shellcheck disable=SC2086 # split on purpose, one type per word
ACCEPT=$(echo $TYPES | tr ' ' ,)

if [ "${NODE_NAME:-}" = "${REGISTRY_NODE:-}" ]; then
  ENDPOINT=${LOCAL_ENDPOINT:-}
  PREFIX=${LOCAL_PREFIX:-}
else
  ENDPOINT=${REMOTE_ENDPOINT:-}
  PREFIX=${REMOTE_PREFIX:-}
fi

# The value of response header $2, named in lower case, in wget -S output $1, without its
# parameters or a trailing CR.
header() {
  printf '%s\n' "$1" | awk -v name="$2" '
    { i = index($0, ":") }
    i && tolower(substr($0, 1, i - 1)) ~ ("^ *" name "$") {
      value = substr($0, i + 1); sub(/^ +/, "", value); sub(/[;\r].*/, "", value); found = value
    }
    END { print found }'
}

verdict() {
  if [ -n "${REPOSITORY:-}" ]; then
    repository=$REPOSITORY
    tag=${REFERENCE:-}
  else
    repository=$(head -n 1 "$TARGET_DIR/repository" 2>/dev/null) || repository=
    tag=$(head -n 1 "$TARGET_DIR/tag" 2>/dev/null) || tag=
  fi
  if [ -z "$ENDPOINT" ]; then
    echo "$CHECK: no mirror endpoint for node ${NODE_NAME:-unset}" >&2
    echo 0
    return
  fi
  if [ -z "$repository" ] || [ -z "$tag" ]; then
    echo "$CHECK: no repository and reference, from the environment or $TARGET_DIR, so there is nothing to pull" >&2
    echo 0
    return
  fi
  manifests="$ENDPOINT/v2/$PREFIX$repository/manifests"
  # busybox wget exits non-zero on a refused connect, a timeout and any status other than 2xx.
  if ! response=$(wget -q -S -T "$TIMEOUT_S" -O /dev/null --header "Accept: $ACCEPT" "$manifests/$tag" 2>&1); then
    echo "$CHECK: GET $manifests/$tag failed: $response" >&2
    echo 0
    return
  fi
  digest=$(header "$response" docker-content-digest)
  served=$(header "$response" content-type)
  if [ -z "$digest" ]; then
    echo "$CHECK: GET $manifests/$tag answered with no Docker-Content-Digest" >&2
    echo 0
    return
  fi
  # busybox wget sends each --header as its own line; GNU wget keeps only the last of a name.
  set --
  for type in $TYPES; do
    [ "$type" = "$served" ] || set -- "$@" --header "Accept: $type"
  done
  [ -n "$served" ] && set -- "$@" --header "Accept: $served"
  if error=$(wget -q -T "$TIMEOUT_S" -O /dev/null "$@" "$manifests/$digest" 2>&1); then
    echo 1
  else
    echo "$CHECK: GET $manifests/$digest, served as ${served:-no Content-Type}, failed: $error" >&2
    echo 0
  fi
}

write_once() {
  tmp=$(mktemp "$TEXTFILE_DIR/$CHECK.prom.XXXXXX") || {
    echo "$CHECK: cannot create a temp file in $TEXTFILE_DIR" >&2
    return 1
  }
  success=$(verdict)
  now=$(date +%s)
  {
    # HELP lines must match disk-health.sh byte for byte: node_exporter drops a family whose HELP
    # differs.
    printf "# HELP homelab_check_success 1 when the check's last verdict was up, 0 when down.\n"
    printf '# TYPE homelab_check_success gauge\n'
    printf 'homelab_check_success{check="%s"} %s\n' "$CHECK" "$success"
    printf "# HELP homelab_check_last_run_timestamp_seconds Unix time the check's last verdict was taken.\n"
    printf '# TYPE homelab_check_last_run_timestamp_seconds gauge\n'
    printf 'homelab_check_last_run_timestamp_seconds{check="%s"} %s\n' "$CHECK" "$now"
    printf "# HELP homelab_check_deadline_seconds Longest legitimate gap between two of the check's writes.\n"
    printf '# TYPE homelab_check_deadline_seconds gauge\n'
    printf 'homelab_check_deadline_seconds{check="%s"} %s\n' "$CHECK" "$DEADLINE_S"
  } > "$tmp"
  # 0644 keeps the contract's mode for other readers (mktemp creates 0600).
  if ! { chmod 0644 "$tmp" && mv "$tmp" "$TEXTFILE_DIR/$CHECK.prom"; }; then
    rm -f "$tmp"
    echo "$CHECK: cannot replace $TEXTFILE_DIR/$CHECK.prom" >&2
    return 1
  fi
}

while :; do
  write_once || true
  [ "$ONCE" = 1 ] && exit 0
  sleep "$INTERVAL_S"
done
