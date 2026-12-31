# netpol-baseline — default-deny NetworkPolicies for the cluster

Renders the baseline NetworkPolicy for both `homelab`
(`k8s/roles/netpol-baseline/builder.py:homelab_baseline`) and `observability`
(`k8s/roles/netpol-baseline/builder.py:observability_baseline`), plus a
per-workload override, one function each in `builder.py`, for a service that needs a
tighter or looser allow-list than the baseline
(`tests/k8s/edge/test_netpol_baseline_labels.py::test_every_exempt_workload_is_selected_by_its_own_policy`). Deploys no workload of its own.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=netpol-baseline` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Renders nothing runnable** — NetworkPolicy objects plus one verify Job
  (`k8s/roles/netpol-baseline/builder.py:verify`, rendered as `netpol-baseline-verify`) that verifies the
  policies actually fence what they claim to. Its legs and its readiness gate both read the
  target table `netpol_baseline_probe_targets` in `defaults/main.yml`. Add a target as a row
  there, never as a second Job.
- **Pins no image.** The Job runs `k8s_python_image`, the image every verify Job runs.
- **The baseline selects every pod in the namespace** EXCEPT one carrying
  `netpol-baseline-exempt` (a workload with its own, tighter policy).
  `netpol_baseline_enforced: false` disables enforcement entirely without deleting the rendered
  policy.
- **Observability namespace has its own levers** (`netpol_baseline_obs_enforced`,
  own node-CIDR list) — rolled out and back independently of
  `homelab`'s.
- **The probe also tests the `flux-system` fence**, which the flux role owns. Its table rows
  carry plane `flux-system`, which has no lever, so they run whatever
  `netpol_baseline_enforced` and `netpol_baseline_obs_enforced` say. Each flux Service maps
  port 80 to a different pod port, so those rows set `service_port` for the leg to dial and
  keep `port` as the pod port the fence names. The table comment in `defaults/main.yml` has
  the columns.
- **The observability policies are deferred.** `builder.py:deferred` writes
  `networkpolicy-observability`, `-prometheus`, `-loki` and `-alertmanager`, which the
  renderer emits as `netpol-baseline-deferred`. A policy for a namespace another role creates
  belongs in `deferred`, because that Kustomization waits for the role that creates it
  (`scripts/renderer/renderer_lib/cluster.py:NAMESPACE_ROLE_VARS`).

## Notable

- **Both boolean levers coerce oddly.** They go through `ansible_bool` in the builder, so a typo
  like `fasle` is silently `False`: the allow-all body renders and the deploy reports green
  while nothing is fenced. The role's tasks
  asserted the values before they applied anything. Flux runs no task, so `LEVER_ASSERTS` in
  `tests/test_netpol_baseline_flux_gates.py` holds the same predicates and applies them to the
  render context, which CI runs before a typo can merge.
- **The exempt-workload list is read as an exact set, live** — a name absent from the cluster
  is a widening about to happen; a cluster workload missing from the list is fenced by
  nothing. The `exempt` check of the verify
  Job's `gate` initContainer lists the `netpol-baseline-exempt` pods in each
  namespace that has a baseline. It runs after the apply, so drift fails the Job and
  the revision's soak acts on it.
  `tests/k8s/edge/test_netpol_baseline_labels.py` pins the set against the policies.
- **Every `refused` row needs a fence that refuses the Job.** The table covers the workloads that
  only their own fence protects, such as n8n and zot. Before a merge,
  `k8s/roles/netpol-baseline/tests/test_netpol_baseline_verify.py::test_every_refused_row_has_a_fence_that_refuses_the_verify_pod`
  reads the rendered fences of each row. Live, the Job runs when a policy or a row of this role
  changes, so an edit to another role's fence is proven at its next run.
- **`netpol_baseline_node_cidrs` are `/32` host addresses on purpose** — a `/16` here would
  silently cancel the whole policy.
- **Flux orders the role last.** `K8S_APPLIES_LAST` in `scripts/renderer/template_filters/toposort.py`
  gives the role an edge onto every other k8s entry. The renderer's ordering turns that into
  a dependency of `netpol-baseline` on every other flux-owned tag and on every other tag's
  `-deferred` Kustomization. `netpol-baseline-deferred` depends on `netpol-baseline`, and
  `netpol-baseline-verify` on `netpol-baseline-deferred`. Flux's `wait` and that ordering
  hold the role until every other rollout is Ready.
- **A failed workload change leaves these policies unapplied.** The role depends on every
  other tag, so a revision whose workload change fails its `wait` never reaches
  `netpol-baseline` or its verify Job.
- `builder.py:deferred` holds the deferred file list.
- **`k8s/roles/netpol-baseline/builder.py:verify` is the probe's Flux form.** The Job runs
  `files/netpol_baseline_verify.py` twice. Its `gate` initContainer reads the targets'
  EndpointSlices through the API server and runs the `exempt` check, and its main container
  dials the probe's legs through `flux_job_connect`. Both read the same
  `netpol_baseline_probe_active` table. The function's docstring carries the
  `DECIDED:` notes on the digest and the initContainer.
  `scripts/renderer/tests/manifests/test_renderer_job_census.py::test_the_live_bundle_passes_every_row`
  runs the Job census over its render.
- **The gate counts an endpoint only when its `ready` is explicitly true**, though the API
  reads an absent `ready` as true. Most legs are inverted and pass on a failed connection, so
  an endpoint of unknown readiness cannot open the gate
  (`k8s/roles/netpol-baseline/files/netpol_baseline_verify.py:ready`). pihole's sibling guard
  reads the same `EndpointState` the other way.

## Where a per-workload policy lives

A per-workload policy has three homes. What the policy reads, and what the workload's deploy
needs, decides which one.

- **In this role**, when the policy reads one of this role's variables: the
  `netpol_baseline_enforced` lever or `netpol_baseline_node_cidrs`. Role defaults are
  role-scoped, so neither resolves in another role. Every policy function of
  `builder.py` reads one of them.
  Each one but `homelab_baseline` and `callers` also carries a `# DECIDED:`
  marker naming the shape the callers model below cannot express: an ipBlock, a from-less
  open port, UDP, a second port, a cross-namespace peer or a non-`app:` peer.
- **As data on the `containers_list` entry**, when the fence is one port and a list of caller
  pods: `netpol_from: [apps]`, rendered through
  `scripts/renderer/builders/edge.py:networkpolicy`. The `callers` function of `builder.py` renders
  a fence for every entry carrying the key, behind the `netpol_baseline_enforced` lever. A
  sub-workload with no entry of its own is a `netpol_fences: [{app, port,
  from}]` item on its role's entry, carrying its own label and port (freshrss's feed cache).
  So is the fence of an entry with no `port` (mosquitto).
  `netpol_role_owned: true` on the entry moves the fence to the entry's own role: the renderer
  writes it to that role's `networkpolicy-fences.yaml`, and the loop here skips it
  (`scripts/renderer/template_filters/homepage_tiles.py:caller_fences`). No builder writes it.
  `homepage_widget: true` on an entry adds `homepage` to its callers, because homepage's
  dashboard widget dials that ClusterIP. Every renderer reads the callers through the
  `netpol_callers` filter in `scripts/renderer/template_filters/homepage_tiles.py`, never `netpol_from`
  alone, so the key reaches role-owned fences too.
  `role_owned: true` does the same for a `netpol_fences` item.
  `tests/k8s/edge/test_netpol_from.py` fails if a policy name renders from two roles.
- **In the workload's own role**, when the workload's deploy depends on the policy:
  - A workload in `netpol_baseline_exempt_workloads` keeps its complete fence beside it:
    headlamp, n8n, zot, prowlarr's flaresolverr and karakeep's chrome. Exempt, it is
    fenced by nothing else.
    headlamp's single-caller fence is `netpol_from` on its entry with `netpol_role_owned: true`,
    and flaresolverr's calls `edge.networkpolicy` directly because its port is a prowlarr
    role default.
  - A backend that the pod's startup waits on ships with the pod. The precedents are
    authelia's session store and the karakeep backends.
    authelia's and karakeep's are `netpol_fences` items with `role_owned: true`.
  - The additive caller rules of the *arr stack and qbittorrent live with the workload they
    admit callers to. sonarr's, radarr's, prowlarr's and qbittorrent's caller lists
    are `netpol_from` on their entries, with `netpol_role_owned: true`.

**A policy change and the workload change it fences can land in one PR.** Flux applies
`netpol-baseline` after every other tag (`K8S_APPLIES_LAST`), so the workload rolls before
its policy changes. `docs/adr/background/networkpolicy-slice-answers.md` records why that
order matters. A new backend the pod waits on goes in the workload's role instead, so one
tag carries both.
