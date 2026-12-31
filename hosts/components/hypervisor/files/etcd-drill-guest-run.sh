#!/usr/bin/env bash
# etcd-drill-guest-run.sh — restore the newest off-box etcd snapshot inside the throwaway guest.
#
# Shipped by daniel-server's hypervisor component. etcd-restore-drill-vm copies it into the guest
# with the k3s binary, the cluster token and the R2 env file, at the paths a k3s server node holds
# them, and calls it over ssh as root. It runs only there: `k3s server --cluster-reset` assumes it
# is the only k3s on the host.
#
# Usage: etcd-drill-guest-run --await-agent NODE [--detached]
# --await-agent names the Node the agent guest registers, which the run waits for. --detached
# starts the run in the background and returns at once; the output lands in /var/tmp/etcd-drill.out
# and the exit code in /var/tmp/etcd-drill.rc. It reads /etc/rancher/k3s/etcd-s3.env
# (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, ETCD_S3_BUCKET, ETCD_S3_ENDPOINT).
#
# Exit 0 = the snapshot restored and served its objects, and the agent joined. Non-zero = it did
# not, and the message says which stage. restore.log and server.log stay in the scratch dir for
# the orchestrator to pull; the guest is destroyed afterwards.
#
# WHY THE GUEST LISTS WITH CURL. `k3s etcd-snapshot list` does not talk to S3 itself. Since k3s
# 1.29 the etcd-snapshot subcommands authenticate to a RUNNING k3s server's supervisor API and
# list through it, and this guest holds a token and no server. So the guest lists the bucket with
# a SigV4 ListObjectsV2. k3s then downloads and restores the newest offbox-* snapshot itself, with
# the `--etcd-s3` flags docs/recovery/k3s-etcd-restore.md gives.
#
# WHY IT USES k3s RATHER THAN etcdutl. The obvious shape is `etcdutl snapshot status` plus a
# standalone etcd. Neither etcdutl nor etcdctl is installed here, and fetching one introduces a
# version-skew question against whatever etcd k3s embeds — a drill whose own tooling might be
# the thing that fails is not evidence. `k3s server --cluster-reset` is the same binary that
# WROTE the snapshot, so the format question cannot arise.
#
# WHAT IT PROVES, AND WHAT IT CANNOT. It proves the snapshot is complete, readable by this k3s
# version, and that the Kubernetes objects come back — namespaces, workloads, PVCs, the object
# graph a rebuild depends on. The guest is what makes it evidence: that host has no encryption key
# of its own, so the API server can only list Secrets by using the key the snapshot's own
# bootstrap blob carried — which is the path a rebuilt host takes. It reports Secret COUNT
# (presence) and deliberately never decodes one.
#
# It also proves the agent handshake. The scratch server listens on the guest's routable address,
# and the run waits for a k3s agent in a second guest, started with the cluster token, to register
# Node NODE. The agent trusts the restored CA through the token's hash and gets its client
# certificates from the restored server. NODE must be a node the snapshot does not hold, and the
# run fails if any restored pod is bound to it: a kubelet runs every pod bound to its node, and a
# restored pod carries real credentials. It does not prove that daniel-server rejoins under its own
# name and node password, that Longhorn reattaches, or that a restore works onto a replacement
# host.
#
# WHAT STAYS UNTESTED in the restore command itself. daniel-box has a k3s settings file that turns
# S3 on through a cluster Secret, and the guest has none.
#
# The encryption key IS in the snapshot: the contents of encryption-config.json ride inside the
# snapshot's /bootstrap blob (verified against k3s v1.36.3+k3s1), encrypted with the cluster
# token. The artifact that has to survive daniel-box is therefore
# /var/lib/rancher/k3s/server/token. docs/recovery/k3s-etcd-restore.md carries the evidence and
# the re-verify command.
#
# WHAT `k3s server --cluster-reset` NEEDS, from the v1.36.4 source. In order:
#
#   1. it needs <data-dir>/server/token to EXIST; --token-file does not satisfy it — and the
#      file is only a pre-check: the VALUE must arrive as --token or K3S_TOKEN, or k3s mints a
#      random one and overwrites the file (see the restore stage comment)
#   2. the reset stage starts its own listeners, so isolation flags belong on BOTH invocations
#   3. --disable-agent does not stop the supervisor client load-balancer on 127.0.0.1:6444;
#      --lb-server-port is the flag
#   4. with --etcd-s3, --cluster-reset-restore-path takes the snapshot's name in the bucket
#   5. after all four, the run can wedge in "Waiting to retrieve agent configuration; server is
#      not ready" — 17 minutes on 6 seconds of CPU, against ~60s when it resolves. It is a port
#      collision inside this script's own isolation flags — see the port block.

set -euo pipefail

S3_ENV=/etc/rancher/k3s/etcd-s3.env
# The cluster token, staged by the orchestrator. `--cluster-reset` derives its encryption material
# from it, and the scratch data-dir has no `server/token`.
TOKEN_FILE=/var/lib/rancher/k3s/server/token
SCRATCH="/var/tmp/etcd-restore-drill.$$"
# Where a --detached run leaves its output and exit code for the orchestrator to poll.
OUT=/var/tmp/etcd-drill.out
RC=/var/tmp/etcd-drill.rc
# Four listeners from three flags. PORT is the supervisor and the only place the API server is
# served to clients; PORT+1 is the API server's internal listener; LB_PORT is the supervisor LB;
# LB_PORT-1 is the API-server LB.
PORT=7443
SUPERVISOR_PORT=$PORT
LB_PORT=7448
READY_TIMEOUT=180
AWAIT_AGENT=""
# The agent starts before the scratch server and retries, so this covers the server's own start too.
AGENT_TIMEOUT=300
# The DaemonSet controller makes a new node's pods a moment after it registers, so the bound-pod
# check reads again after this long.
AGENT_SETTLE=30
# A run can wedge in k3s's "Waiting to retrieve agent configuration" loop, so the restore stage has
# its own bound (the loop takes ~60s when it resolves).
RESTORE_TIMEOUT=600

die() { echo "etcd-drill-guest-run: $*" >&2; exit 1; }
log() { echo "[$(date -u +%H:%M:%S)] $*"; }

verify_restored_objects() {
  ns=$("${KUBECTL[@]}" get namespaces --no-headers 2>/dev/null | wc -l)
  deploys=$("${KUBECTL[@]}" get deployments -A --no-headers 2>/dev/null | wc -l)
  pvcs=$("${KUBECTL[@]}" get pvc -A --no-headers 2>/dev/null | wc -l)
  secrets=$("${KUBECTL[@]}" get secrets -A --no-headers 2>/dev/null | wc -l)
  crds=$("${KUBECTL[@]}" get crd --no-headers 2>/dev/null | wc -l)
  nodes=$("${KUBECTL[@]}" get nodes -o jsonpath='{range .items[*]}{.metadata.name}={.status.nodeInfo.kubeletVersion}{" "}{end}' 2>/dev/null)

  echo
  echo "restored from : ${SNAPSHOT:-unknown}"
  echo "nodes         : ${nodes:-unknown} (versions recorded in the snapshot)"
  echo "namespaces    : $ns"
  echo "deployments   : $deploys"
  echo "PVCs          : $pvcs"
  echo "CRDs          : $crds"
  echo "secrets       : $secrets (presence only — encrypted at rest, never decoded by this drill)"
  echo

  [[ "$ns" -ge 3 ]]      || die "only $ns namespaces — the snapshot restored but carries no cluster"
  [[ "$deploys" -ge 1 ]] || die "no deployments in the restored set"
  [[ "$pvcs" -ge 1 ]]    || die "no PVCs in the restored set — a rebuild would have nothing to reattach"
}

# Waits for an agent to register Node AWAIT_AGENT, then refuses any restored pod bound to it.
verify_agent_node() {
  local deadline=$((SECONDS + AGENT_TIMEOUT)) kubelet="" pods
  log "waiting up to ${AGENT_TIMEOUT}s for an agent to register node $AWAIT_AGENT"
  until kubelet=$("${KUBECTL[@]}" get node "$AWAIT_AGENT" \
                    -o jsonpath='{.status.nodeInfo.kubeletVersion}' 2>/dev/null) && [[ -n "$kubelet" ]]; do
    (( SECONDS < deadline )) || die "no agent registered node $AWAIT_AGENT in ${AGENT_TIMEOUT}s"
    sleep 5
  done
  sleep "$AGENT_SETTLE"
  # `-o name` prints nothing for an empty list: kubectl's "No resources found" goes to stderr, which
  # must stay out of the count. A failed list must not read as zero pods.
  pods=$("${KUBECTL[@]}" get pods -A --field-selector "spec.nodeName=$AWAIT_AGENT" -o name 2>/dev/null) \
    || die "could not list the pods bound to $AWAIT_AGENT; server.log in the scratch dir says why"
  pods=$(grep -c . <<<"$pods" || true)
  echo "agent node    : $AWAIT_AGENT registered, kubelet $kubelet, $pods pod(s) bound after ${AGENT_SETTLE}s"
  [[ "$pods" -eq 0 ]] || die "$pods restored pod(s) are bound to $AWAIT_AGENT, so its kubelet would run them with real credentials"
}

# Every isolation port and path goes to BOTH k3s invocations: `--cluster-reset` also brings up the
# apiserver LB and would bind 6444.
ISOLATION_ARGS=(--data-dir "$SCRATCH"
                --disable-agent
                --https-listen-port "$PORT"
                --supervisor-port "$SUPERVISOR_PORT"
                # A third listener: the supervisor client LB binds 127.0.0.1:6444 and
                # `--disable-agent` does not stop it.
                --lb-server-port "$LB_PORT"
                # A loopback advertise address needs the endpoint reconciler off: the API server
                # refuses to start with one, and only `none` accepts any address.
                --kube-apiserver-arg=endpoint-reconciler-type=none
                # Needed on BOTH invocations: the live server encrypts Secrets at rest and the key
                # rides in the snapshot's bootstrap blob; without it the scratch API server cannot
                # list Secrets.
                --secrets-encryption
                # The restored APIServices point at nonexistent pod IPs; the default egress selector
                # would hang each call to a timeout.
                --egress-selector-mode=disabled
                # The reset stage runs a control plane too, and an agent may join during it.
                --disable-scheduler)
# The serving stage alone. With no agent of its own and no flannel, the scratch server puts no pod
# traffic between the drill's guests, which the staging fence's pod-CIDR drop depends on.
SERVE_ARGS=(--write-kubeconfig="$SCRATCH/drill.kubeconfig"
            --write-kubeconfig-mode=600
            "--disable=traefik,servicelb,metrics-server,local-storage"
            --disable-cloud-controller
            --disable-network-policy
            --flannel-backend=none)

# Sourced by the orchestrator for PORT and by the tests; everything below does real work.
if [[ "${BASH_SOURCE[0]}" != "${0}" ]]; then
  return 0
fi

DETACHED=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --await-agent) AWAIT_AGENT="${2:?--await-agent needs a node name}"; shift 2 ;;
    --detached) DETACHED=1; shift ;;
    -h|--help)  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
    *)          die "unknown argument: $1" ;;
  esac
done
[[ -n "$AWAIT_AGENT" ]] || die "--await-agent NODE is required"
[[ "$(id -u)" == "0" ]] || die "must run as root (k3s server needs it)"

# --detached: run in the background owning none of the caller's descriptors, and return at once.
# The orchestrator polls $RC over fresh ssh; a held session can hang after the drill died.
if [[ "$DETACHED" == "1" ]]; then
  rm -f "$RC" "$OUT"
  # shellcheck disable=SC2016
  OUT="$OUT" RC="$RC" nohup sh -c '"$0" "$@" >"$OUT" 2>&1; echo $? >"$RC"' \
    "$0" --await-agent "$AWAIT_AGENT" >/dev/null 2>&1 </dev/null &
  echo "started (pid $!); output in $OUT, exit code in $RC when done"
  exit 0
fi

[[ -r "$S3_ENV" ]] || die "$S3_ENV is missing — the orchestrator did not stage it"
[[ -r "$TOKEN_FILE" ]] || die "$TOKEN_FILE is missing — the orchestrator did not stage it"
command -v k3s >/dev/null || die "k3s not on PATH"
log "k3s binary: $(k3s --version 2>/dev/null | head -1)"

listen=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}')
[[ -n "$listen" ]] || die "this guest has no routable IPv4 address to serve an agent on"
LISTEN_ARGS=(--bind-address "$listen" --advertise-address "$listen" --tls-san "$listen")

# A root-only env file the orchestrator stages, so it is not in this repo for shellcheck to
# follow. Sourced with `set -a` so AWS_* reach k3s as environment rather than as argv.
set -a
# shellcheck source=/dev/null
. "$S3_ENV"
set +a
: "${AWS_ACCESS_KEY_ID:?not set in $S3_ENV}" "${AWS_SECRET_ACCESS_KEY:?not set in $S3_ENV}"
: "${ETCD_S3_BUCKET:?not set in $S3_ENV}" "${ETCD_S3_ENDPOINT:?not set in $S3_ENV}"

log "listing off-box snapshots in s3://${ETCD_S3_BUCKET}/etcd-snapshots"
# Credentials via a config on stdin, never argv. R2 signs against region `auto`.
listing="$(printf 'user = "%s:%s"\n' "$AWS_ACCESS_KEY_ID" "$AWS_SECRET_ACCESS_KEY" |
  curl -fsS --max-time 300 -K - --aws-sigv4 "aws:amz:auto:s3" \
    "https://${ETCD_S3_ENDPOINT}/${ETCD_S3_BUCKET}/?list-type=2&prefix=etcd-snapshots/offbox-")" \
  || die "the listing leg failed (ListObjectsV2 against ${ETCD_S3_ENDPOINT})"
SNAPSHOT="$(printf '%s\n' "$listing" | grep -o '<Key>etcd-snapshots/offbox-[^<]*</Key>' \
            | sed 's|<Key>etcd-snapshots/||; s|</Key>||' | LC_ALL=C sort | tail -1)" || true
[[ -n "$SNAPSHOT" ]] || die "no offbox-* object under etcd-snapshots/ (listing: ${listing:0:300})"
log "drilling snapshot: $SNAPSHOT"

S3_ARGS=(--etcd-s3
         --etcd-s3-bucket "$ETCD_S3_BUCKET"
         --etcd-s3-endpoint "$ETCD_S3_ENDPOINT"
         --etcd-s3-folder etcd-snapshots
         --etcd-s3-region auto)

stop_server() {
  local rc=$?
  if [[ -n "${SERVER_PID:-}" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    log "stopping the scratch API server (pid $SERVER_PID)"
    kill "$SERVER_PID" 2>/dev/null || true
    # Wait on the PID rather than polling by name: a pgrep loop matches itself and never exits.
    tail --pid="$SERVER_PID" -f /dev/null 2>/dev/null || true
  fi
  exit $rc
}
trap stop_server EXIT INT TERM

# `install -d -m 700`: this holds the cluster token and a restored etcd database, and /var/tmp is
# world-traversable.
install -d -m 700 "$SCRATCH"
install -d -m 700 "$SCRATCH/server"
# The token must reach k3s two ways: the file seeds the `server/token` pre-check, but k3s takes the
# password from K3S_TOKEN and otherwise overwrites the file.
# The environment keeps it out of argv, where `ps` would show it.
install -m 600 "$TOKEN_FILE" "$SCRATCH/server/token"
K3S_TOKEN="$(<"$TOKEN_FILE")"
export K3S_TOKEN
log "restoring into $SCRATCH"
# --cluster-reset restores and exits; it does not stay running.
rc=0
timeout --signal=TERM --kill-after=30 "$RESTORE_TIMEOUT" \
  k3s server \
    --cluster-reset \
    --cluster-reset-restore-path="$SNAPSHOT" \
    "${ISOLATION_ARGS[@]}" \
    "${LISTEN_ARGS[@]}" \
    "${S3_ARGS[@]}" >"$SCRATCH/restore.log" 2>&1 || rc=$?
if [[ $rc -ne 0 ]]; then
  tail -20 "$SCRATCH/restore.log" >&2
  if [[ $rc -eq 124 || $rc -eq 137 ]]; then
    die "restore stage exceeded ${RESTORE_TIMEOUT}s and was killed, which usually means the wedged
  agent-config loop, not a bad snapshot — see the header."
  fi
  die "restore stage failed — see $SCRATCH/restore.log"
fi
log "restore stage completed"

log "starting a scratch API server on $listen:$PORT"
k3s server "${ISOLATION_ARGS[@]}" "${LISTEN_ARGS[@]}" "${SERVE_ARGS[@]}" >"$SCRATCH/server.log" 2>&1 &
SERVER_PID=$!

KUBECTL=(k3s kubectl --kubeconfig "$SCRATCH/drill.kubeconfig")
deadline=$((SECONDS + READY_TIMEOUT))
until "${KUBECTL[@]}" get --raw /readyz >/dev/null 2>&1; do
  kill -0 "$SERVER_PID" 2>/dev/null || { tail -20 "$SCRATCH/server.log" >&2; die "scratch server exited during startup"; }
  if (( SECONDS >= deadline )); then
    { echo "== /readyz?verbose"; "${KUBECTL[@]}" get --raw '/readyz?verbose'
      echo "== listeners"; ss -ltnp 2>/dev/null | grep -E ':(7[0-9]{3}|2379) '
      echo "== server.log tail"; tail -20 "$SCRATCH/server.log"; } >&2 2>&1
    die "scratch server never became ready in ${READY_TIMEOUT}s"
  fi
  sleep 2
done
log "scratch API server is serving the restored objects"

verify_restored_objects
verify_agent_node

log "DRILL PASSED — this snapshot restores and serves its objects"
