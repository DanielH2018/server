# Lessons from Fencing the Pods

These are the traps to check when you fence a workload or change who calls it. Each one was found by
watching the live cluster. [Network Rules Between Pods](networkpolicy-default-deny.md) says how the
rules work.

## Find every caller first

- **A sidecar carries its pod's identity.** A `crowdsec-agent` sidecar that sat beside Authelia
  reached CrowdSec as `app: authelia`. A policy that did not admit that label crash-looped the
  sidecar, which made the pod unready. That broke SSO on every protected route for about 17 minutes
  while the Authelia container stayed healthy. `crowdsec_k8s_sidecar_agents` in
  `k8s/vars.yml` lists the pods that carry one.
- **Search the workload's own role too.** A search that skips the callee's role misses init
  containers and sibling workloads. A denied init container wedges the new pod in `Init` while the
  old pod keeps serving, so the Deployment reads 1/1 and the rollout never completes.
- **One role can render several workloads.** Fence and check each one, and look for a second policy
  that covers one of them.
- **Search for probe and verify callers, including their control connections.** A Job or a
  `kubectl run` pod that dials a fenced service needs an entry like any other caller.
- **Search for variables as well as names.** A host caller cannot use cluster DNS, so it dials a
  Service address that a variable names, such as `k8s_zot_cluster_ip`. Search `hosts/components/`
  as well as `k8s/roles/`.
- **Callers can run the other way.** Prowlarr writes indexers into sonarr and radarr, so both must
  admit it. A census that records only who queries whom misses that.
- **Two services can share a name.** `loki` in `observability` and `loki-homelab` in `homelab` both
  listen on 3100. Read the address the caller's manifest sets.
- **A VPN client cannot dial a ClusterIP.** wg-easy drops peer traffic to the pod and Service
  ranges (`k8s/roles/wg-easy/builder.py:peer_cluster_drop`), so no policy admits it. Clients reach
  services by hostname through Traefik.

## Which source address a caller has

| Caller | What the policy sees | How to admit it |
|---|---|---|
| A pod, to a ClusterIP on either node | The pod's own address | `podSelector` |
| A pod, to a LoadBalancer VIP | The pod's own address | `podSelector` |
| A pod, to another node's own address, outside any Service | The sending node's LAN address | `ipBlock` |
| A host process, to a pod on the same node | That node's `cni0` | `ipBlock` |
| A host process, to a pod on the other node | The sending node's `flannel.1` | `ipBlock` |

- **A pod's traffic to an address outside the pod and Service networks is masqueraded.** The
  receiver reads the address of the pod's node, never the pod's own.
- **The baseline admits only `cni0` in `homelab`.** A host caller on the other node is refused.
  Admit the sending node's `flannel.1` in the callee's own policy, as nut's and zot's policies do.
- **Mosquitto admits both kinds of source.** zigbee2mqtt dials the MetalLB VIP and is admitted by
  its label. The nodes' `cni0` addresses come from the baseline, for the kubelet's probes, and they
  admit any host process on the broker's node.
- **A persistent connection does not reappear in a log.** zigbee2mqtt and Home Assistant hold MQTT
  sessions for days, so a short log window shows only kubelet probes.
- **An address that looks unused may not be.** `flannel.1` addresses end in `.0`, which reads like a
  network address. Get evidence before you remove one.

## Ports

**A NetworkPolicy matches the pod's port, not the Service's.** kube-proxy translates the Service
port before the policy sees the packet. A policy that named Traefik's Service ports 80 and 443
denied every in-cluster caller, while the same route answered 200 from the LAN. Check `targetPort`
for every service you fence.

`k8s/roles/traefik/defaults/main.yml` sets Traefik's pod ports, as `traefik_k8s_http_port` and
`traefik_k8s_https_port`.

A wrong port on a verify Job row that expects a refusal passes. Nothing listens there, so the
connection fails as if the fence worked.

## Order of a deploy

**Workloads roll first, and the policies apply last.** A per-workload policy alone does not admit
Traefik. `K8S_APPLIES_LAST` in `scripts/renderer/template_filters/toposort.py` makes
`netpol-baseline` depend on every other tag. A revision whose workload change fails its `wait`
therefore never applies the policies.

A backend that a pod's startup waits on is the exception. Its policy ships in the workload's own
role, so one tag carries both.

A partial run is the hazard. On 2026-08-20 a deploy stopped at a rollout timeout, and the policies
applied over workloads that had not changed. Home Assistant, Uptime Kuma, Scrutiny and Loki
returned 5xx for about 17 minutes.

A NetworkPolicy change restarts no pod. Only the verify Job and the callers show its effect.

## A probe that fails for no reason

**Retry a connection that depends on the probe pod's own labels.** kube-router learns a new pod's
address a few seconds after the pod starts. A Job's pod is seconds old when it dials, so a rule that
selects it by label can refuse it at first. A rule with no `from:`, and a connection that expects a
refusal, do not need the retry. The verify Job retries its control connection, to a fenced pod that
admits the label `netpol-probe: control`. A fenced target proves that the admit path works. An open
target would prove only that the probe has a network.

## Reading a result

- **Change one thing at a time.** A scrape-target count rises after a rollout, because Prometheus
  still holds the old pods' series.
- **Passing callers do not prove a fence.** Only a refused connection from an unlisted pod shows
  that the fence denies anything.
- **A 302 from an Authelia route proves nothing** about the backend.
