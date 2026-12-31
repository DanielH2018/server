# system-upgrade — system-upgrade-controller and the servers' k3s Plans

The controller (SUC), its Plan CRD and two Plans, `k3s-server` and `k3s-agent`, in the
`system-upgrade` namespace. The `k3s-pi` role adds daniel-pi5's Plan. SUC replaces the k3s binary on the nodes the Plans select, and
nothing else upgrades k3s. The decision is
`docs/adr/0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=system-upgrade` gates the rollout
- **Images:** `rancher/system-upgrade-controller` (`system_upgrade_controller_image`), `python`
  (`k8s_python_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **The Plans select the nodes in `system_upgrade_nodes`.** The list in `defaults/main.yml` holds
  `daniel-box` and `daniel-server`. A node joins the list only after its
  host package installs the `k3s-gates` component, because each Plan's `prepare` runs
  `/host/usr/lib/homelab/k3s_gates.py`. Both Plans, and `k3s-pi`, render an empty list as
  `no-node-selected`, a hostname no node carries, and setting the list back to empty is the
  durable pause.
  `k8s/roles/system-upgrade/tests/test_system_upgrade_role.py` holds that an empty
  list matches no node.
- **Never add daniel-pi5 to `system_upgrade_nodes`.** Each listed node gates promotion, and nothing
  may wait for the Pi. `k8s/roles/k3s-pi/CLAUDE.md` has its upgrade.
- **The k3s pin lives in `defaults/main.yml`.** `k3s_version`, `k3s_install_script_url` and
  `k3s_install_script_sha256` live here, so a pin change routes to this Flux-owned tag.
  `hosts/bootstrap-host.sh` installs that version on a fresh host. `SYSTEM_UPGRADE_DEFAULTS` in
  `scripts/lib/repo_paths.py` names it for the Python readers.
- **The controller and the CRD are vendored** under `files/upstream/`, byte for byte, pinned by
  `system_upgrade_controller_version` and the `system_upgrade_vendored_manifests` items in
  `defaults/main.yml`. `scripts/dev/vendor_manifest.py` checks the pin and refreshes the copies.
  No render may fetch a URL.
- **Two patches change upstream objects**, both under `files/patches/`. A kustomize patch is
  copied verbatim and cannot read a variable, so
  `k8s/roles/system-upgrade/tests/test_system_upgrade_role.py` holds the image and deadline
  literals equal to their keys in `defaults/main.yml`. The resources have no key, because only
  the patch reads them.
  - `system-upgrade-controller.yaml` pins the controller image by digest and sets the pod's
    `priorityClassName` to the platform tier's class. It also sets the controller's
    requests and limits, because the kernel kills a BestEffort pod before any other when
    memory runs out, whatever its class. Changing them rolls the controller pod.
  - `system-upgrade-controller-env.yaml` sets the default Job deadline, no maximum, and the Job
    backoff limit. A maximum would also end `k3s-pi`'s Job, which has no deadline.
    The controller reads its environment at start, so a change moves `checksum/controller-env` in
    the other patch, which rolls the pod. The role test prints a stale checksum. Never change this
    patch in the PR that moves `k3s_version`, or a Job can start under the old environment.
- **The tag renders `prune: false`** (`flux_prune: false`, with the `DECIDED:` marker beside it
  in `defaults/main.yml`), because its render holds the Plan CRD and
  `scripts/renderer/tests/bundle/test_renderer_crd_census.py` refuses a CRD under prune. A Plan
  removed from the render stays live until the operator deletes it (**operator-only**):
  `sudo k3s kubectl -n system-upgrade delete plan <name>`.
- **The tag is forward-only** (`flux_forward_only: true`). A failed or timed-out revision holds
  without a reset, so `promote` never lowers the Plans below a version a node already runs.
- **The Kustomization judges the Plans.** `flux_health_check_exprs` and `flux_timeout` in
  `defaults/main.yml` render as `spec.healthCheckExprs` and `spec.timeout`
  (`scripts/lib/k8s_roles.py:role_defaults`). The expressions compare `status.latestVersion` with the
  Plan's own `spec.version` after SUC's `+` to `-` mapping, because a Plan has no
  `observedGeneration`. They never name the pin. Flux can apply a bumped Plan before the root
  Kustomization delivers the matching spec, and the running check keeps the expressions it
  started with, so a pin in them never matches. A selector-only
  change keeps the version and the hash, so its evidence is each node's
  `plan.upgrade.cattle.io/<plan>` label against the Plan's `status.latestHash`, never the
  Kustomization.
- **The gates' identity is `k3s-plan`** (`k8s/roles/system-upgrade/builder.py:rbac`): a ClusterRole that reads
  nodes, Longhorn volumes and backups and Plans, and a Role in `kube-system` that reads the
  `coredns` Deployment and the `kube-controller-manager` Lease by `resourceNames`. SUC hashes
  `serviceAccountName` into a Plan's `latestHash`, so the account landed while no node is
  selected.
- **The namespace denies all ingress**
  (`k8s/roles/system-upgrade/builder.py:default_deny_ingress`). The controller
  declares no container port, so no netpol-baseline probe row can prove the policy live, and
  the render test is the whole proof.
- **`prepare` runs a script the host package ships.** `/host/usr/lib/homelab/k3s_gates.py`
  comes from the `k3s-gates` component (`hosts/components/k3s-gates/component.yml`). A Plan
  that selects a node without it fails `prepare`, the closed direction.
- **`system-upgrade-verify` compares each node's binary with the pin.** The renderer
  writes one Job per node in `system_upgrade_nodes` from `k8s/roles/system-upgrade/builder.py:verify`, and
  Flux runs them once `flux/system-upgrade` reads Ready. Each Job reads its Node as `k3s-plan`
  and hashes `/usr/local/bin/k3s`, mounted read-only by hostPath, against
  `k3s_binary_sha256_amd64`. A node at the pin whose sum differs fails the Job, which turns
  `flux/system-upgrade-verify` red and holds promotion. A node on another version reads
  pending and passes, and a completed Job does not run again on its own. After a paused node
  reaches the pin, the operator deletes the Jobs and Flux re-creates them
  (`docs/recovery/upgrades/k3s-upgrade.md`, *Check a node's binary after a pause*). The script is `files/system_upgrade_verify.py`, delivered by ConfigMap,
  because the Job census refuses a script from the host.
  `k8s/roles/system-upgrade/tests/test_system_upgrade_verify.py` holds the per-node pinning and
  the mismatch red case, and
  `scripts/renderer/tests/manifests/test_renderer_job_census.py::test_the_live_bundle_passes_every_row`
  holds the census.

## After a change to the API paths the gates read, the operator checks the ServiceAccount

SUC's `prepare` container reads the API as the `k3s-plan` ServiceAccount. Impersonating it needs
more than the read-only account holds, so these are **operator-only**. Each must print `yes`.
The list is the API paths `hosts/lib/k3s_gates.py` reads in its two `prepare` modes. No check
holds it, so a change to those paths updates it by hand.

```bash
cd /home/ubuntu/server && sudo k3s kubectl auth can-i list volumes.longhorn.io --as=system:serviceaccount:system-upgrade:k3s-plan
cd /home/ubuntu/server && sudo k3s kubectl auth can-i list backups.longhorn.io --as=system:serviceaccount:system-upgrade:k3s-plan
cd /home/ubuntu/server && sudo k3s kubectl auth can-i list nodes --as=system:serviceaccount:system-upgrade:k3s-plan
cd /home/ubuntu/server && sudo k3s kubectl auth can-i get deployments.apps/coredns --as=system:serviceaccount:system-upgrade:k3s-plan -n kube-system
cd /home/ubuntu/server && sudo k3s kubectl auth can-i get leases.coordination.k8s.io/kube-controller-manager --as=system:serviceaccount:system-upgrade:k3s-plan -n kube-system
cd /home/ubuntu/server && sudo k3s kubectl auth can-i get plans.upgrade.cattle.io/k3s-server --as=system:serviceaccount:system-upgrade:k3s-plan
```

## Autonomous-role contract

SUC and `homelab-k3s-restart` change state with no human in the loop. This section is their
contract.

- **Scope.** SUC replaces the k3s binary with the pinned version on a selected node, daniel-pi5 last, and never
  drains, cordons or downgrades. The restart unit restarts one k3s unit once per changed config
  hash, inside the window.
- **Mode and arming.** `system_upgrade_nodes`, the node pause label `homelab/k3s-upgrade-paused`,
  and the restart timer's mask.
- **Abort valves.** The `prepare` gates, the Job deadline, the restart unit's gates with their
  SUC and Flux in-flight checks, and one attempt per hash, a killed attempt included.
- **Required evidence.** The Plans' `Complete` condition and `flux/system-upgrade`, the restart
  unit's notice lines and textfile metrics, and the five alerts. `K3sUpgradeJobFailed` is in
  `k8s/roles/observability/files/rules/k3s-upgrade.yaml`.
- **Next-run review.** Read the last bump's Plan conditions and the restart unit's journal
  before widening the scope or narrowing the window.
