# Network Rules Between Pods

Every pod in the `homelab` and `observability` namespaces refuses incoming connections unless a
NetworkPolicy admits the caller. One baseline policy per namespace admits the callers that reach
almost everything: Traefik, Prometheus and the nodes. A workload with other callers has its own
allow list on top. The baseline covers incoming
traffic only, and some apps also have an [outgoing rule](#outgoing-rules).

`k8s/roles/netpol-baseline/CLAUDE.md` holds the rules for editing the role, and says where a
per-workload policy lives. [Lessons from Fencing the Pods](networkpolicy-slice-answers.md) holds the
traps.

## Why the fence exists

Kubernetes admits every pod-to-pod connection by default, and a NetworkPolicy constrains only the
pods it selects. Traefik, Authelia and CrowdSec check traffic that arrives from outside. They do
nothing between pods. Without the baseline, a compromised workload could dial Pi-hole, mosquitto,
Longhorn's API or any app's port directly.

## Outgoing rules

An outgoing rule limits what one app can dial. It admits DNS, the targets it names and, for most
apps, the internet. `scripts/renderer/builders/edge.py:egress` writes it, and
`tests/k8s/edge/test_app_egress.py` lists the apps that have one, with each app's targets.

- **A missing target shows as a timeout** in the app, not as a refusal.
- **A rule names pods and pod ports**, never a Service or its port, because kube-router matches a
  packet after it has translated the Service address.

## Who gets in

| Namespace | The baseline admits |
|---|---|
| `homelab` | Traefik, Prometheus, and each node's `cni0` address |
| `observability` | Traefik, every pod in the namespace, and each node's `cni0` and `flannel.1` address |

- **Other callers** of a `homelab` workload come from `netpol_from` on its `k8s/services.yml` entry,
  or from a function in `k8s/roles/netpol-baseline/builder.py`. Policies add up, so a caller needs
  only one of them.
- **Some ports stay open to every source**, because their callers cannot be listed: Pi-hole's DNS,
  the media, game and VPN ports. Traefik's HTTP redirect and HTTPS ports admit only Cloudflare's
  ranges, the LAN and the pod network. Its `:8080` admits only Prometheus.
- **The observability intra-namespace peer is sound only while one role renders into the
  namespace.** A second role's pods would reach every fenced pod there with no policy change.
  `tests/k8s/rendered_properties/test_rendered_properties.py` enforces that.

`k3s_cni0_gateways` in `k8s/vars.yml` lists the nodes' `cni0` bridge addresses, and
`ip -4 -o addr show cni0` on a node shows its own.

Each LoadBalancer Service is `externalTrafficPolicy: Local`, so an outside client keeps its own
address. `kubectl get services -A` shows which Services have that type.

## Which pods are fenced

The baselines select every pod that does not carry the `netpol-baseline-exempt` label. A workload
is fenced from its first deploy. `netpol_baseline_exempt_workloads` in
`k8s/roles/netpol-baseline/defaults/main.yml` lists the exempt workloads, each with its reason. Each
has its own tighter policy. Selecting it too would widen it, because policies add up. The verify Job
fails the deploy if the live exempt set differs from the list.

To read the live sets:

```bash
kubectl -n homelab get pods -l '!netpol-baseline-exempt' --no-headers | wc -l   # fenced pods
kubectl -n homelab get pods -l netpol-baseline-exempt --no-headers             # the exempt set
kubectl get networkpolicy -A                                                    # every policy
```

Nothing selects the `netpol-baseline: enforced` label that four workloads carry. The
`no-pod-carries-the-old-fence-label` row of
`tests/k8s/rendered_properties/test_rendered_properties.py` names them and refuses a fifth. Drop
the label from one when that workload next changes.

## Roll back

Flux applies this role with `prune: true`, so it deletes a policy that the render drops. The policy
is therefore always rendered, and a variable changes its body. Flip the variable and land the change.

| Variable | Effect |
|---|---|
| `netpol_baseline_enforced: false` | The `homelab` baseline admits everything, which opens every pod it selects |
| `netpol_baseline_obs_enforced: false` | The same for `observability` |

Policies add up, so an open baseline opens a pod that also has a narrower policy. An exempt
workload keeps its own fence. To loosen one workload, add its caller instead. The two empty shapes are exact inverses:

- `ingress: []`, an empty list, **denies everything**.
- `ingress: [{}]`, one empty rule, **allows everything**.

## Write a rule

**Separate list items combine with OR. Sibling keys in one item combine with AND.** The wrong form
admits a whole namespace and still passes a probe that expects a refusal:

```yaml
# WRONG — admits all of homelab, plus traefik pods in the policy's own namespace
from:
  - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: homelab}}
  - podSelector: {matchLabels: {app: traefik}}

# RIGHT — the traefik pod in homelab, and nothing else
from:
  - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: homelab}}
    podSelector: {matchLabels: {app: traefik}}
```

- A bare `podSelector` always means the policy's own namespace.
- A port in a policy is the pod's port, not the Service's.
- **Node addresses are `/32`.** Both pod networks sit inside `10.42.0.0/16`, and `ipBlock` matches
  the source address whether or not it is a pod. A `/16` would admit every pod and cancel the fence.

## What the cluster enforces

| Fact | Evidence |
|---|---|
| kube-router enforces ingress policies | k3s default; `--disable-network-policy` is not passed |
| kube-router enforces egress policies, except in the first seconds of a pod's life | measured 2026-11-25 on both nodes; [Pods Refuse Traffic by Default](../0009-networkpolicy-default-deny-ingress.md) |
| Kubelet probes need no ingress rule | `flaresolverr` admits only prowlarr and passes its probe |
| A `podSelector` cannot select a `hostNetwork` pod | `node-exporter`, MetalLB's `speaker` |
| `hostPort` traffic arrives with a node address, so it needs an `ipBlock` | zot's policy |

The baseline declares no egress rule, so no pod loses cluster DNS.

## Check that the fence holds

The `netpol-baseline-verify` Job runs after each apply. It dials targets from a pod that no allow
list names, and passes only on a refusal. `netpol_baseline_probe_targets` in the role's defaults
lists the targets. Add a target as a row there. The Job first checks that each target has a ready
endpoint, so a target that is down cannot read as fenced.

- **A liveness check must use a route without Authelia.** Authelia answers an unauthenticated
  request before Traefik reaches the pod, so a 302 proves nothing about the backend.
- **Some callers cannot be probed at deploy time.** A dashboard widget reaches a service through
  Traefik's address, so the callee's rule needs `app: traefik`, not the widget's own label. Host
  timers and CronJobs are not running at deploy time. Some callers are configured in an app's
  database, such as sonarr's download client, and no search of the repo finds them.

## Why it works this way

- **2026-08-16.** One baseline plus exceptions, rather than an allow list per workload. A full list
  costs about 50 hand-written policies, each of which fails silently days later when it misses a
  caller. The baseline is a superset, so any one workload can be tightened later.
- **2026-08-20.** The baselines select by exemption label, not `podSelector: {}`. A bare selector
  would have added the baseline's callers to the workloads that have a tighter policy.
