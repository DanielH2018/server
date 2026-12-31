#!/usr/bin/env bash
# Provision the tools that load the alert plane's and the servers' configs, then run one of them.
#
# EVERY TOOL BUT PINT FOLLOWS AN IMAGE PIN.
# `observability_k8s_prometheus_image`, `observability_k8s_alertmanager_image` and
# `observability_k8s_collector_image` in the observability role's defaults,
# `loki_homelab_k8s_alloy_image` in the loki-homelab role's, `traefik_k8s_image` in the traefik
# role's and `k8s_loki_image` in k8s/vars.yml (for lokitool and loki)
# decide which release is fetched. A Renovate image bump therefore moves the tool in the same PR,
# and the tool CI checks with is the one the pod runs.
#
# PINT FOLLOWS ITS OWN PIN. cloudflare/pint ships no image the cluster runs, so `pint_version`
# below is its version, and a Renovate regex manager in renovate.json bumps it.
#
# THE SUMS FILE DECIDES WHAT IS UNPACKED. Each archive is checked against its release's sums
# file, `sha256sums.txt` for Prometheus's projects, `checksums.txt` for pint, `SHA256SUMS`
# for Loki, `traefik_v<version>_checksums.txt` for Traefik and the archive's own `.sha256` for
# the collector, before anything unpacks it. The
# collector's sums file holds the bare digest with no file name. A digest missing from the sums file fails the same
# way as a wrong one, so a partial download or a renamed asset never reaches the cache.
#
# THE STAMP, NOT THE DIRECTORY, IS THE GUARD. A version directory holding files but no stamp
# is a half-finished unpack and is fetched again. The stamp is written only after a clean
# unpack, as `scripts/validate/vale.sh` does for its style package.
#
# THE CACHE IS IN THE GIT COMMON DIR, SO EVERY WORKTREE OF A CLONE SHARES IT. The tools live in
# `$(git rev-parse --git-common-dir)/alert-tools/`, which is `.git/alert-tools/` of the main
# checkout. A cache inside each checkout would download about 150 MB per fresh worktree on its
# first alert-plane commit, and fail that commit offline. Each user on a host has its own
# clone, so one uid owns the cache. Outside a git
# checkout the script fails rather than fall back to a per-checkout cache.
#
# THE LOCK IS ON THE alert-tools/ DIRECTORY, NOT ON A VERSION DIRECTORY. The critical section
# removes the version directory, so a lock held on it would leave every waiter holding a lock
# on a deleted inode. The parent is opened read-only on fd 9, so no lock file is created. The
# lock and the stamp together make concurrent provisions from several worktrees safe.
#
# A SUPERSEDED VERSION IS REMOVED ONCE ITS SUCCESSOR HAS BEEN STAMPED FOR 14 DAYS. Each image bump
# otherwise leaves its old version directory behind, about 100 MB for Prometheus or Loki. When the
# pinned version's stamp is older than the grace, a run removes every directory of the same tool
# whose stamp is older than the pin's. A newer directory, such as a Renovate branch's, stays. A
# worktree on a base from before the bump keeps its version for the grace, which outlasts the
# worktree pruner's few-day age-out. The prune takes the cache lock without waiting, so a run
# that finds a provision in progress skips it.
#
# ALLOY, OTELCOL-CONTRIB, LOKI AND TRAEFIK ARE PROVISIONED ONLY WHEN ASKED FOR. Alloy's release
# binary is 570 MB unpacked (167 MB zipped) and the collector's 413 MB (115 MB as a tarball), and
# only the four config checks run these programs. The other four tools do not wait on those fetches.
#
# ALERT_TOOLS_ARCHIVES KEEPS THE DOWNLOADS. When it names a directory, each verified archive and
# its sums file are copied to `$ALERT_TOOLS_ARCHIVES/<name>-<version>/`, and a later fetch of
# that version reads them from there instead of curling. The digest is checked either way. CI
# points it at a cached directory for the four tools provisioned on demand, and keys that cache on
# `--archive-key`.
#
# With no arguments the script provisions the four other tools and exits 0. That is how CI
# provisions before the hooks run. With a tool's name it provisions, then runs that tool with
# the remaining arguments. With `--cache-key` it fetches nothing and prints the four other
# tools' versions, which CI keys its cache of them on. `--archive-key` prints the versions of the
# four provisioned on demand.
#
# Run: scripts/validate/alert_tools.sh [--cache-key|--archive-key|promtool|amtool|pint|lokitool|alloy|otelcol-contrib|loki|traefik [arg ...]]
set -euo pipefail

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"
  exit 0
fi

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
defaults="$repo/k8s/roles/observability/defaults/main.yml"
loki_defaults="$repo/k8s/roles/loki-homelab/defaults/main.yml"
# --path-format=absolute because a main checkout's common dir is otherwise the relative `.git`;
# under a git hook GIT_DIR overrides -C.
common_dir="$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)"
cache="$common_dir/alert-tools"
# The trap removes the fetch directory on any exit, so a failed curl or refused digest leaves
# nothing under the cache.
tmp=""
trap 'if [[ -n "$tmp" ]]; then rm -rf "$tmp"; fi' EXIT

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64 | arm64) arch=arm64 ;;
  *)
    echo "alert_tools.sh: no release asset for architecture $(uname -m)" >&2
    exit 1
    ;;
esac

# Prints the release version an image pin names; the `v` is optional because Prometheus tags
# `vX.Y.Z` and Loki `X.Y.Z`.
image_version() {
  local line version
  line="$(grep -m1 -E "^$2:" "$1" || true)"
  version="$(printf '%s\n' "$line" | sed -nE 's/^[^:]+:[^:]+:v?([0-9]+\.[0-9]+\.[0-9]+)(@.*)?$/\1/p')"
  if [[ -z "$version" ]]; then
    echo "alert_tools.sh: no X.Y.Z tag on '$2' in $1" >&2
    return 1
  fi
  printf '%s\n' "$version"
}

superseded_grace_days=14

#######################################
# Remove the version directories of one tool that the pinned version superseded past the grace.
# Globals:
#   cache, superseded_grace_days
# Arguments:
#   The cache name, the pinned version's directory, and that directory's stamp.
#######################################
prune_superseded() {
  local name="$1" dir="$2" stamp="$3" other
  if [[ -z "$(find "$stamp" -mmin "+$((superseded_grace_days * 1440))" -print -quit)" ]]; then
    return 0
  fi
  exec 8<"$cache"
  if flock -n 8; then
    for other in "$cache/$name"-*/; do
      other="${other%/}"
      if [[ "$other" != "$dir" && "$other/.provisioned" -ot "$stamp" ]]; then
        rm -rf "$other"
      fi
    done
  fi
  exec 8<&-
}

#######################################
# Fetch, verify and unpack one tool unless its stamped version directory already exists.
# Globals:
#   cache, tmp (set while a fetch is in progress), ALERT_TOOLS_ARCHIVES (optional)
# Arguments:
#   The cache name (prometheus, alertmanager, pint, loki, alloy or otelcol-contrib), its version, the release download
#   URL, the archive's name without its extension, that extension (`tar.gz` or `zip`), the
#   sums file's name, the binary's path inside the archive, and the name to install it under.
# Outputs:
#   Errors on STDERR.
#######################################
provision() {
  local name="$1" version="$2" url="$3" base="$4" ext="$5" sums="$6" member="$7" binary="$8"
  local dir="$cache/$name-$version"
  local stamp="$dir/.provisioned"
  local want got kept=""
  if [[ -n "${ALERT_TOOLS_ARCHIVES:-}" ]]; then
    kept="$ALERT_TOOLS_ARCHIVES/$name-$version"
  fi

  if [[ "$(cat "$stamp" 2>/dev/null || true)" == "$base" ]]; then
    prune_superseded "$name" "$dir" "$stamp"
    return 0
  fi
  mkdir -p "$cache"
  exec 9<"$cache"
  # -w rather than an indefinite block; the holder's tarball fetch can take about 6 minutes, so the
  # bound sits well above it.
  if ! flock -w 1200 9; then
    echo "alert_tools.sh: timed out waiting for the $cache lock" >&2
    return 1
  fi
  # Re-read under the lock: a waiter that queued behind the winner finds the tool fetched.
  if [[ "$(cat "$stamp" 2>/dev/null || true)" != "$base" ]]; then
    rm -rf "$dir"
    tmp="$(mktemp -d "$cache/.fetch.XXXXXX")"
    # The speed bound aborts a connection stalling below 1 KB/s for a minute; --retry rides out a
    # transient 5xx.
    if [[ -n "$kept" && -f "$kept/$base.$ext" && -f "$kept/$sums" ]]; then
      echo "alert_tools.sh: $name $version: using the kept archive in $kept" >&2
      cp "$kept/$base.$ext" "$kept/$sums" "$tmp/"
    else
      curl -fsSL --retry 5 --retry-delay 10 --speed-limit 1024 --speed-time 60 -o "$tmp/$base.$ext" "$url/$base.$ext"
      curl -fsSL --retry 5 --retry-delay 10 --speed-limit 1024 --speed-time 60 -o "$tmp/$sums" "$url/$sums"
    fi
    want="$(awk -v f="$base.$ext" '$2 == f || NF == 1 {print $1}' "$tmp/$sums")"
    got="$(sha256sum "$tmp/$base.$ext" | cut -d' ' -f1)"
    if [[ -z "$want" || "$want" != "$got" ]]; then
      echo "alert_tools.sh: $base.$ext has sha256 $got, and $sums lists '${want:-nothing}'" >&2
      return 1
    fi
    if [[ -n "$kept" ]]; then
      mkdir -p "$kept"
      cp "$tmp/$base.$ext" "$tmp/$sums" "$kept/"
    fi
    # Prometheus's tarballs hold `<base>/promtool`, pint's `pint-linux-<arch>` at the root, Loki's
    # zip `lokitool-linux-<arch>`; Python's zipfile unpacks the zip so no `unzip` is needed.
    if [[ "$ext" == "zip" ]]; then
      python3 -m zipfile -e "$tmp/$base.$ext" "$tmp"
    else
      tar xzf "$tmp/$base.$ext" -C "$tmp" "$member"
    fi
    mkdir -p "$dir"
    install -m 0755 "$tmp/$member" "$dir/$binary"
    rm -rf "$tmp"
    tmp=""
    printf '%s\n' "$base" >"$stamp"
  fi
  exec 9<&-
}

# Renovate's cloudflare/pint manager rewrites this line; keep it a literal.
pint_version="0.91.0"
prometheus_version="$(image_version "$defaults" observability_k8s_prometheus_image)"
alertmanager_version="$(image_version "$defaults" observability_k8s_alertmanager_image)"
loki_version="$(image_version "$repo/k8s/vars.yml" k8s_loki_image)"
# Functions, so a missing pin of one of these fails only a call that needs it.
alloy_pin() { image_version "$loki_defaults" loki_homelab_k8s_alloy_image; }
collector_pin() { image_version "$defaults" observability_k8s_collector_image; }
traefik_pin() { image_version "$repo/k8s/roles/traefik/defaults/main.yml" traefik_k8s_image; }
# CI keys its cache of these four tools on this line, so the key moves only when a pin does.
if [[ "${1:-}" == "--cache-key" ]]; then
  echo "prometheus-$prometheus_version-alertmanager-$alertmanager_version-pint-$pint_version-loki-$loki_version"
  exit 0
fi
if [[ "${1:-}" == "--archive-key" ]]; then
  alloy_version="$(alloy_pin)"
  collector_version="$(collector_pin)"
  traefik_version="$(traefik_pin)"
  echo "alloy-$alloy_version-otelcol-$collector_version-loki-$loki_version-traefik-$traefik_version"
  exit 0
fi
prometheus_base="prometheus-$prometheus_version.linux-$arch"
alertmanager_base="alertmanager-$alertmanager_version.linux-$arch"
provision prometheus "$prometheus_version" \
  "https://github.com/prometheus/prometheus/releases/download/v$prometheus_version" \
  "$prometheus_base" tar.gz sha256sums.txt "$prometheus_base/promtool" promtool
provision alertmanager "$alertmanager_version" \
  "https://github.com/prometheus/alertmanager/releases/download/v$alertmanager_version" \
  "$alertmanager_base" tar.gz sha256sums.txt "$alertmanager_base/amtool" amtool
provision pint "$pint_version" \
  "https://github.com/cloudflare/pint/releases/download/v$pint_version" \
  "pint-$pint_version-linux-$arch" tar.gz checksums.txt "pint-linux-$arch" pint
provision loki "$loki_version" \
  "https://github.com/grafana/loki/releases/download/v$loki_version" \
  "lokitool-linux-$arch" zip SHA256SUMS "lokitool-linux-$arch" lokitool

case "${1:-}" in
  "") exit 0 ;;
  promtool) tool="$cache/prometheus-$prometheus_version/promtool" ;;
  amtool) tool="$cache/alertmanager-$alertmanager_version/amtool" ;;
  pint)
    tool="$cache/pint-$pint_version/pint"
    # scripts/validate/pint/live.hcl reads it as ENV_PROMETHEUS_CLUSTER_IP.
    PROMETHEUS_CLUSTER_IP="$(awk '$1 == "observability_prometheus_cluster_ip:" {print $2}' "$repo/k8s/vars.yml")"
    export PROMETHEUS_CLUSTER_IP
    ;;
  lokitool) tool="$cache/loki-$loki_version/lokitool" ;;
  alloy)
    alloy_version="$(alloy_pin)"
    provision alloy "$alloy_version" \
      "https://github.com/grafana/alloy/releases/download/v$alloy_version" \
      "alloy-linux-$arch" zip SHA256SUMS "alloy-linux-$arch" alloy
    tool="$cache/alloy-$alloy_version/alloy"
    ;;
  otelcol-contrib)
    collector_version="$(collector_pin)"
    collector_base="otelcol-contrib_${collector_version}_linux_$arch"
    provision otelcol-contrib "$collector_version" \
      "https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download/v$collector_version" \
      "$collector_base" tar.gz "$collector_base.tar.gz.sha256" otelcol-contrib otelcol-contrib
    tool="$cache/otelcol-contrib-$collector_version/otelcol-contrib"
    ;;
  loki)
    # Not `loki`, which names lokitool's directory: the prune of one would match the other.
    provision lokiserver "$loki_version" \
      "https://github.com/grafana/loki/releases/download/v$loki_version" \
      "loki-linux-$arch" zip SHA256SUMS "loki-linux-$arch" loki
    tool="$cache/lokiserver-$loki_version/loki"
    ;;
  traefik)
    traefik_version="$(traefik_pin)"
    provision traefik "$traefik_version" \
      "https://github.com/traefik/traefik/releases/download/v$traefik_version" \
      "traefik_v${traefik_version}_linux_$arch" tar.gz "traefik_v${traefik_version}_checksums.txt" traefik traefik
    tool="$cache/traefik-$traefik_version/traefik"
    ;;
  *)
    echo "alert_tools.sh: unknown tool '$1'; expected promtool, amtool, pint, lokitool, alloy, otelcol-contrib, loki or traefik" >&2
    exit 2
    ;;
esac
shift
exec "$tool" "$@"
