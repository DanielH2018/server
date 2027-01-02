# How Flux Deploys

Flux deploys every k8s service on the cluster. Its source controller, Kustomize controller and
notification controller run in the `flux-system` namespace. The `promote` workflow publishes each
green master commit as a signed artifact, and Flux applies that artifact, Flux itself included.
No other path deploys a workload. `k8s/roles/flux/CLAUDE.md` holds the rules for editing the role.

This page covers these jobs:

- **Stop, undo or resume a deploy**: [A held or failed deploy](#a-held-or-failed-deploy).
- **Read what Flux does**, and what its alerts mean: [Alerts](#alerts) and
  [Reading Flux objects](#reading-flux-objects).
- **Stop one service**: [Stopping one service](#stopping-one-service-flux_suspend).
- **Recover a broken or rebuilt Flux**: [Recovering Flux by hand](#recovering-flux-by-hand) and
  [Bootstrapping Flux on a rebuilt cluster](#bootstrapping-flux-on-a-rebuilt-cluster).
- **Remove a service**: [Retiring a flux-owned service](#retiring-a-flux-owned-service).

## A held or failed deploy

When a deploy fails its check, `promote` writes the repository variable `DEPLOY_HOLD`. No deploy
runs while it reads anything but `none`. `land.sh` also refuses to merge a PR that changes a
role, a secret the cluster reads or the service list. Read the hold before you change anything:

```bash
gh variable get DEPLOY_HOLD -R DanielH2018/server
uv run python scripts/diagnostics/probe.py landing
```

`probe.py landing` also shows whether `prod` is `last-good`. `prod` is the version Flux applies,
and `last-good` is the last version that passed its check.

**To stop all deploys**, set a hold with a reason. An agent may set a hold without asking. Read
the variable first, because a set over a standing hold replaces the commit it records, which
`land.sh` and the reset check read.

```bash
gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server
```

A hold stops new deploys only. To stop one service, see
[Stopping one service](#stopping-one-service-flux_suspend). To stop Flux itself, see
[Stopping everything](#stopping-everything).

### Clearing a hold

Find the value in this table, do what its row says, then clear.

| `DEPLOY_HOLD` reads | Was the cluster put back? | What next |
|---|---|---|
| `<commit> failed=<names>` | Yes, to `last-good`. Not when the reset itself failed. | Read why the named parts failed. Land a fix or a revert (*Undo a change*). For a cause outside the commit, repair it, then see *A failed deploy Job*. |
| `<commit> unverified` | The check ended with no verdict. `probe.py landing` shows whether `prod` is `last-good`. | When `prod` is not `last-good`, dispatch [the reset](#the-reset-input) first (**operator-only**). Then clear. |
| `<commit> stateful=<names>` | No. The commit gives a snapshot role a new version, so a reset could put the old version on changed data. | Work [the revert runbook](../recovery/drills/volume-snapshot-drills.md#choosing-the-branch). Its last step clears the hold. |
| `<commit>` alone | No. A [forward-only tag](#forward-only-tags) failed, or its gate refused the commit before anything moved. | Fix forward. Never revert. |
| `<commit> suspended-changed=<tags>` | Nothing moved. | Merge a commit that reverts the change or resumes the tag, then clear. A clear without one holds again. |
| A word that someone set | Nothing moved. | Ask whoever set it. Before you resume a suspended tag, follow [Break Glass](../recovery/break-glass.md#before-you-clear-deploy_hold-or-resume-a-suspended-tag). |

**An agent session clears a `<commit> failed=<names>` hold itself, without asking**, and only
with this command. The pull request it names is the fix or the revert, and holds nothing else:

```bash
./scripts/deploy_tools/land.sh --pr <fix PR> --arm-merge --await-merge --clear-deploy-hold --detach && cc-wait land <fix PR>
```

The landing checks three conditions (`scripts/deploy_tools/land_lib/hold_clear.py`):

- **The cluster is back.** `prod` and `last-good` name the same bundle. Flux has applied it to
  `homelab` and to each failed name, and each is Ready.
- **The fix is tested.** The landing merges only a green head, and clears the hold only after
  CI on master is green for the merge.
- **The fix goes in first.** The hold bars every other pull request that changes a service until
  the fix is published. The landing then sets `DEPLOY_HOLD` to `none` and dispatches `promote` for
  the fix. An earlier clear could deploy the failed commit again, because `decide` promotes the
  newest commit that is published and green.

Any other hold, or a read that fails, makes the landing merge nothing and leaves the hold. When a
condition stops holding after the merge, the hold stays and the landing ends `promote-held`. The
same command then goes on from there. The verdict line says whether the hold was cleared, which
commit it named and why. The session tells the operator each time.

A fix that changes a forward-only pin still needs `DEPLOY_HOLD` at `none` before it merges, so the
operator clears the hold for it.

**Every other hold is the operator's to clear**: `unverified`, `stateful=`,
`suspended-changed=`, a commit alone, and a word that someone set. So is a `failed=` hold whose
reset failed or whose cause lies outside the commit. An agent runs the clear once the operator
says so in the session. Set `DEPLOY_HOLD` back to `none`, then dispatch `promote` for the tip of
master:

```bash
gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>
```

`decide` promotes the newest eligible commit, a fix that merged after the failed commit
included. With no newer commit it promotes the failed one again.

Two faults hold again after a clear:

- **A failed Job that stands under an unchanged name.** Flux does not re-run it (*A failed
  deploy Job*).
- **A broken daniel-pi5 that still reads Ready.** The `homepage` Deployment prefers that node
  for its second copy, so a pod that cannot start there fails the rollout. When the failed name
  is `homepage` and its stuck pod is on daniel-pi5, first run
  `sudo k3s kubectl cordon daniel-pi5` on daniel-box (**operator-only**). After the repair, run
  `sudo k3s kubectl uncordon daniel-pi5`, or the node stays unused.

### A failed deploy Job

A promotion runs Jobs before and after a tag applies. Flux never re-runs a failed Job under the
same name. Deleting a Job is **operator-only**.

| Kustomization | What failed, and what still runs | Next step |
|---|---|---|
| `<tag>-snapshot` | The snapshot before the update. `<tag>` did not apply, so its data is unchanged. | Fix the cause and delete the Job, and Flux creates it again. The tag's next version also renames it. |
| `<tag>-prepull` | The image pull before the update, after three retries. `<tag>` did not apply. A pull that only outlasts its timeout keeps going, and a later retry applies `<tag>`. | Fix the cause and delete the Job, or land a new image tag, which renames it. |
| `traefik-precheck` | The CrowdSec LAPI rejected the bouncer key. The old Traefik pod serves. | Follow *To recover from a failed `traefik-precheck`* in [Secret Rotation](secret-rotation.md). |
| `pihole-precheck` | pihole-2 had no ready endpoint, so the first Pi-hole did not roll. | Repair pihole-2. Deleting the Job does not release the hold. When only a new version of the first Pi-hole repairs pihole-2, land a PR that sets `pihole_k8s_sibling_guard` to `false`. |
| `<tag>-verify` | The check after the update. | For a cause outside the commit, delete the Job before the clear, by [the drills page](../recovery/drills/volume-snapshot-drills.md#a-verify-job-that-failed-for-an-environmental-reason). |
| `soak` | A service alerted or its pods failed after the update. | Read the Job's `failed-services:` line (*The soak Job*). For a soak that does not end, see *Ending a stuck soak*. |

### Undo a change

A change that passed its check is undone by a revert. Press *Revert* on the merged pull request,
then land the revert:

```bash
./scripts/deploy_tools/land.sh --pr <revert PR> --arm-merge --await-merge --detach && cc-wait land <revert PR>
```

**While a hold stands**, `land.sh` refuses the revert. For a `failed=` hold that the cluster was
reset from, add `--clear-deploy-hold` to that command (*Clearing a hold*). For any other hold
the operator merges the revert by hand (**operator-only**):

1. Open the revert as a ready pull request, not a draft, and wait for green checks.
1. Merge it on GitHub with *Squash and merge*. Keep any `Removes-Object:` line in the message
   (*Removing an object on purpose*).
1. Wait until CI on master is green for that merge.
1. Clear the hold and dispatch `promote`, with the two commands under *Clearing a hold*. Clear
   only now, because an earlier clear lets the next promotion apply the bad commit again.
1. To see the result, run
   `./scripts/deploy_tools/land.sh --pr <revert PR> --detach && cc-wait land <revert PR>`.

A revert does not undo everything:

- **Never revert an upgrade of k3s, Longhorn or MetalLB.** Fix forward. See
  [the k3s upgrade](../recovery/upgrades/k3s-upgrade.md),
  [the Longhorn upgrade](../recovery/upgrades/longhorn-upgrade.md) and *Forward-only tags*.
- **A revert restores the old image, not the old data.** For a service with a snapshot, work
  [the revert runbook](../recovery/drills/volume-snapshot-drills.md#choosing-the-branch).
- **A host package rolls back its own way.** See
  [Rolling a host back](host-packages.md#rolling-a-host-back).

### The reset input

A `promote` dispatch with `reset_to_last_good` moves `prod` to `last-good` and does nothing else.
Dispatching it is **operator-only**.

```bash
gh workflow run promote.yml -R DanielH2018/server --ref master -f reset_to_last_good=true
```

- **Never reset across a snapshot role with a new version, or a changed forward-only tag.** The old
  version would meet data that the new one may have changed. The reset does not check this.
- **It refuses without a hold**, because the next promotion would move `prod` forward again.
- **It refuses while a run is between its move of `prod` and its verdict.** The refusal names
  `prod`'s commit and the running `promote` runs. Wait for that run's `settle`, or cancel it with
  `gh run cancel <run-id> -R DanielH2018/server`, then dispatch again.
- It refuses a dispatch that also sets `sha` or `verify_drill`, and it ignores the reboot window.

Only the operator's account and the workflow's own `GITHUB_TOKEN` can start or re-run `promote`.
A run that any other account starts skips every job and fails in `refuse-starter`. The reset runs
in the concurrency group `promote-reset`, so it does not wait behind a verification.
`scripts/deploy_tools/promote_lib/reset.py` holds the rules.

### A registry with no `last-good`

A registry with neither `prod` nor `last-good` is the first run. When that run fails its check,
there is nothing to reset to, so `settle` writes the hold and leaves `prod`. Once the hold is
cleared, every `decide` ends as `error`. After a second read confirms that `last-good` is absent,
the operator tags the digest they accept as good (**operator-only**):

```bash
flux tag artifact oci://ghcr.io/danielh2018/homelab-manifests@<digest> --tag last-good
```

## What runs

- **Three controllers, at the release `flux_version` names** in
  `k8s/roles/flux/defaults/main.yml`. helm-controller and the image-automation
  controllers are not installed, because nothing here uses them.
- **Flux applies them**, from `k8s/roles/flux/`'s render under the tag `flux`
  (its entry is in `k8s/services.yml`). The Kustomization `flux` applies the components at `prune: false`, and
  `flux-deferred` applies the sync objects at `prune: true`. No local script applies the
  tag.
- **The install is vendored.** `files/gotk-components.yaml` is the output of `flux install
  --export`, filtered and pinned by digest. Its first line is the pipeline that produced it,
  so a regeneration reviews as that pipeline plus upstream's change. The role's `CLAUDE.md`
  has the regeneration steps.
- **The pods run at `homelab-critical`**, the class of the `platform` tier, beside the image
  registry and the alert bridge. They do not run at upstream's `system-cluster-critical`.

## Upgrading Flux

Renovate opens a manual PR for a new `fluxcd/flux2` release, because its hosted app can bump
`flux_version` but cannot run `flux install`. The PR is finished by regenerating the vendored
file at the new release. Until then, the header test in `tests/k8s/workloads/test_flux_role.py`
fails, because the file's first line still names the old release. Land the finished PR with
`land.sh`; `promote` publishes it, and the Kustomization `flux` rolls the controllers. A
release that breaks the controllers is the first branch of *Recovering Flux by hand*.

### After each Flux upgrade, run the signature drill

The drill proves that the upgraded `source-controller` refuses an unsigned bundle under
`promote`'s identity. It is **operator-only**, because it applies an object by hand. Run it on
daniel-box, after the new controllers read Ready. It never moves `prod`.

Push the unsigned bundle to the tag `verify-drill`, and wait for that run to end green:

```bash
gh workflow run promote.yml -R DanielH2018/server --ref master -f verify_drill=true
```

Then point an `OCIRepository` at the tag, with the same `verify` block as `last-good`:

```bash
kubectl -n flux-system get ocirepository last-good -o json \
  | jq '{apiVersion, kind, metadata: {name: "verify-drill", namespace: "flux-system"}, spec: (.spec | .ref = {tag: "verify-drill"})}' \
  | sudo k3s kubectl apply --field-manager=homelab-operator -f -
kubectl -n flux-system wait ocirepository/verify-drill --for=condition=Ready=false --timeout=2m
kubectl -n flux-system get ocirepository verify-drill -o jsonpath='{.status.conditions[?(@.type=="Ready")].message}{"\n"}'
```

The drill passes when the message says that the signature did not verify, such as `no signatures
found`. Any other message, such as a registry error, proves nothing. A wait that times out
means that the object never read Ready=False, so stop and treat the upgrade as failed. Delete the object
in every case:

```bash
sudo k3s kubectl -n flux-system delete ocirepository verify-drill
```

A regenerated `k8s/roles/flux/files/gotk-components.yaml` also runs CI's
`sops-manifest-type-proof` job, which applies the file to a kind cluster. The bump PR shows
whether the new controllers still deliver a whole secret byte for byte
(*Secrets that ship whole* below).

The notes of a Flux minor release list the Kubernetes versions it supports. Before each bump of
Flux or of the k3s minor, check in `gh release view <tag> -R fluxcd/flux2` that the list holds
the cluster's Kubernetes version.

## The `flux-system` fence

Upstream's `allow-egress` policy is the namespace's default-deny: it selects every pod in
`flux-system` and admits ingress only from pods in that namespace. The role adds
`flux-allow-prometheus`, which admits only the `app: prometheus` pods in `observability` to
the controllers' metrics port. Upstream's `allow-scraping` and `allow-webhooks` policies admit
every namespace, so the filter that generates the vendored file drops both. No Receiver exists, so nothing needs the
webhook port.

netpol-baseline's probe Job tests the fence live on every netpol-baseline deploy. It dials
source-controller, notification-controller and webhook-receiver from the `homelab` namespace,
and each connection must be refused. Each of those Services maps port 80 to a named pod port,
so the probe dials 80. The table row also names the pod port behind it, 9090 for the two
controllers and 9292 for webhook-receiver. `k8s/roles/netpol-baseline/CLAUDE.md` has
the table.

## Metrics

Two sources put Flux in the metrics plane, both in `k8s/roles/observability/`.

- **The `flux` scrape job** reads each controller's `http-prom` port (8080) every minute. It
  finds the pods by discovery, because no Service exposes that port. It drops every series
  whose name ends in `_bucket`, because no rule or board reads a Flux histogram. `_count`
  and `_sum` survive. `up{job="flux"}` is 1 for each of the three controllers while the scrape
  works.
- **kube-state-metrics exports `gotk_resource_info`**, one series per Kustomization and
  `OCIRepository`, with the labels `name`, `exported_namespace`, `ready`, `suspended` and
  `revision`, and on a Kustomization `content_digest` too. The controllers do not export this
  series themselves. A Kustomization's `revision` reads `status.lastAppliedOriginRevision`, so it
  carries `master@sha1:<sha>`. An `OCIRepository`'s `revision` reads
  `status.artifact.revision`, the digest form. A Kustomization's `content_digest` reads the
  `homelab/content-digest` annotation, which the renderer stamps on each Kustomization `<tag>`
  with the tag's `own` digest from `digests.json`. A master commit that leaves the tag's
  directory unchanged keeps it, while `revision` moves on every commit. The config is a defaults variable,
  `observability_ksm_flux_resource_state`, passed to kube-state-metrics as one argument, so a
  change to it rolls kube-state-metrics.

**`suspended` is absent, not `"false"`, on an object Flux is reconciling.** kube-state-metrics
drops a label whose field is absent, and the renderer writes `spec.suspend` only when it is
true. A rule about suspension therefore matches `suspended="true"`.

### The reconcile rate

**Every promotion and every expired 30-minute interval reconciles every Kustomization.** All
follow the one `OCIRepository` `homelab`, and each promotion changes its digest. A change made by
hand in the cluster is therefore undone within 30 minutes. The root Kustomization `homelab`
keeps a 10-minute interval. The extra reconciles are accepted as a cost of the one-artifact
design. A Kustomization that waits on a dependency also requeues every 5 seconds, the
`--requeue-dependency` the flux role sets, and the controller has a 2-CPU limit to pay for that.

If the controller's throttled share goes above 20% over a day, return the flag to 30 seconds.
`chained_timeout.py` sizes `verify`'s wait from the same interval, and `test_chained_timeout.py`
fails when the two differ. This prints the share, from 0 to 1:

```bash
uv run python scripts/diagnostics/probe.py metric \
  'sum(increase(container_cpu_cfs_throttled_periods_total{namespace="flux-system",pod=~"kustomize-controller.*",container="manager"}[1d])) / sum(increase(container_cpu_cfs_periods_total{namespace="flux-system",pod=~"kustomize-controller.*",container="manager"}[1d]))'
```

To read the reconcile rate, use `gotk_reconcile_duration_seconds_count` from the `flux` scrape
job.

## Alerts

The `flux` rule group, `k8s/roles/observability/files/rules/flux.yaml`, pages through
Alertmanager. Every rule carries `service="flux"`.

- **`FluxControllerDown`, critical.** Two rules share the name.
    - One fires when a controller's scrape has failed for 5 minutes. `ScrapeTargetDown` leaves
      the `flux` job out, so one outage pages once.
    - The other fires when a controller has had no scrape target for 5 minutes, or has been
      scraped with no `controller_runtime_reconcile_total` series. Pod discovery finds no
      target for a controller with no pod, so no rule that reads `up == 0` sees that loss. This rule
      carries no shadow label.
- **`FluxNotReady`, warning.** A Kustomization, or the `OCIRepository` `homelab`, has had a
  Ready condition other than `True` for an hour, longer than most landings take. So has the
  `OCIRepository` `last-good`. The rule names those two sources, so the verify drill's
  `verify-drill`, which is meant to read Ready=False, never fires it. The `soak` Kustomization
  reads Ready=Unknown for as long as its Job runs, so the rule fires for `soak` only on
  Ready=False. The Job's deadline sits below the Kustomization's `timeout`, so a stuck soak ends Ready=False and fires it. The rule also
  fires when kube-state-metrics has been scraped for an hour with no `gotk_resource_info`
  series for the root Kustomization. That loss would otherwise leave this rule and
  `FluxSuspended` quiet. Its alert carries no `exported_namespace`, and its description
  points at the kube-state-metrics log. Read that log for a Forbidden or a
  custom-resource-state config error, and compare the Flux CRD versions with
  `k8s/roles/observability/defaults/main.yml:observability_ksm_flux_resource_state`.
- **`FluxSuspended`, warning.** A Kustomization has been suspended for more than 24 hours.
  A role's `flux_suspend` and a hand suspend both count.
- **`FluxWorkersSaturated`, warning.** For 30 minutes, every `kustomize-controller` reconcile
  worker has been busy and its work queue has not been empty, so applies are queueing.
    - The rule compares `controller_runtime_active_workers` with
      `controller_runtime_max_concurrent_reconciles` for `controller="kustomization"`, and
      reads `workqueue_depth` for the queue. It reads the maximum from its gauge, never a
      literal, because the flux role sets `--concurrent` from `k8s_rollout_batch_width`.
      The three series come from the `flux` scrape job, so the rule adds no series.
    - A broad revision fills the workers for hours while it progresses. The rule therefore
      reports queueing, not a failed deploy. It is a warning without `verify="true"`, so
      the promotion soak, which reads only alerts carrying `severity="critical"` or
      `verify="true"`, never reads it.
    - **The gap `verify`'s timeout cannot see.** A revision queues a reconcile of every
      Kustomization on the source, changed or not. An unchanged Kustomization that is
      unhealthy holds a worker for its whole `timeout`, retries after its `retryInterval`,
      and holds one again. The bundle does not say which Kustomizations are unhealthy, so
      the timeout leaves them out. When as many of them fail at once as there are workers,
      every apply queues, the fix included, and `verify` times out on a changed name that
      never applied. This rule is what reports that state.
    - **A suspend frees a worker within one `timeout`.** Suspending an unhealthy Kustomization needs no
      worker, because a suspend is an API write. Nothing shows that a suspend ends a
      health-check wait already in progress, so each held worker frees when its current wait
      ends. The suspended Kustomization then does not retry.

Flux posts nothing to Discord itself: a failed apply that a retry clears stays quiet, and
`FluxNotReady` reports one that lasts. The error text is on the Kustomization and in
`kustomize-controller`'s log.

`k8s/roles/observability/tests/rules/flux.test.yaml` fires each rule and holds a
case one evaluation short of each hold. A lost `gotk_resource_info` leaves `FluxNotReady`'s
readiness arms and `FluxSuspended` quiet.

### The deploy-pipeline alerts

The `deploy-pipeline` rule group,
`k8s/roles/observability/files/rules/deploy-pipeline.yaml`, pages on `promote`'s own
state. monitor-bridge reads that state each 300-second cycle and serves it as seven gauges, one
series each, which the `deploy-pipeline` scrape job collects. The rules read five of them:

- `homelab_deploy_hold_active` reads 1 while `DEPLOY_HOLD` reads anything but `none`.
- `homelab_deploy_hold_age_seconds` is the time since `DEPLOY_HOLD` was last written while a
  hold stands, and 0 otherwise.
- `homelab_deploy_unpromoted_age_seconds` is the time since the oldest green master commit that
  `prod`'s commit lacks went green, and 0 when there is none.
- `homelab_deploy_prod_digest_match` reads 1 when `prod`'s digest in GHCR equals
  `PROD_DIGEST`, and also while `PROD_DIGEST` reads `none` and no `prod` tag exists.
- `homelab_deploy_reboot_window_active` reads 1 inside the no-promotion window of the
  weekly reboot, where `promote.py decide` defers every promotion. monitor-bridge derives it from the
  `weekly_reboot_*` variables, using the widest window any target has: `VERIFY_CAP_S` before
  the reboot, until the alert mute for the weekly reboot ends.

The sixth, `homelab_deploy_read_timestamp_seconds`, is the epoch second the cycle read that
state. No rule reads it. The deploy page reads it beside
`homelab_deploy_unpromoted_age_seconds`, the age it dates
(`hosts/components/deploy-ui/CLAUDE.md`, *Rules for editing the daemon and the page*).

The seventh, `homelab_deploy_last_good_pushed_timestamp_seconds`, is the epoch second
`last-good`'s commit was pushed to master. No rule reads it either. The deploy page reads it
to clear a landing whose soak failed once a later soak passed past its merge. It has no
series while `last-good` does not exist or its commit is off the page of green runs the
exporter reads.

Every rule carries `service="deploy-pipeline"`. That value names no deploy tag, so no
`probe.py health` gate reads these alerts, and a standing hold cannot fail the `flux` role's
gate.

- **`DeployHoldActive`, warning.** A hold has stood for 12 hours, so `promote` moves `prod`
  nowhere. The deploy page shows a hold at once. Read the hold with `probe.py landing`, and
  clear it as [Clearing a hold](#clearing-a-hold) says.
- **`PromotionStalled`, warning.** A green master commit that `prod` lacks went green more
  than 2 hours ago, and no hold stands. Either `promote` is not running, or its runs end
  without moving `prod`, such as a run that never settles and leaves every later run
  reporting `current`. Read the workflow's recent runs. A run that ended without its
  `settle` job is named in the next run's Decide step, and that run's `reconcile` job
  moves `last-good` or writes the hold
  ([A promotion that never settles](#a-promotion-that-never-settles)). After a move, `reconcile`
  dispatches a run for master's newest green commit, so that commit does not wait for the
  next merge. A hold silences this alert, because
  `DeployHoldActive` pages that state once it lasts. The reboot window silences it too, because
  `promote` defers inside it on purpose and the run dispatched at its end promotes. The alert
  stays quiet for 30 minutes after the window ends, which covers that run's build and verify.
- **`ProdMovedOutsidePromote`, critical.** `prod`'s digest has differed from `PROD_DIGEST` for
  15 minutes. `promote` writes `PROD_DIGEST` each time it moves `prod`, so either something
  else moved the tag, or `promote` moved it and the write failed. Flux follows `prod`, so
  production runs whatever the tag names now. The 15 minutes cover the gap between a move and
  its write, plus one exporter cycle.
- **`DeployPipelineExporterAbsent`, warning.** For 15 minutes, either the scrape job is gone
  from `prometheus.yml`, or monitor-bridge is scraped without a gauge the deploy alerts read. A read
  that fails exports no series for what it feeds, never a 0, and so does a deleted variable
  or an empty token. monitor-bridge logs one `deploy-pipeline:` line each cycle naming the
  read that failed. A failed scrape of the job pages as `ScrapeTargetDown`, so this rule leaves
  that case alone.

`k8s/roles/observability/tests/rules/deploy-pipeline.test.yaml` fires each alert and
holds a case where each one stays silent.

## A `containers_list` change reaches Flux

The flux role reads `containers_list`, because each controller's priority class derives from
the `flux` entry's tier. So an added, removed or reordered entry changes the `flux` tag's
render, beside every other role that reads the list, and Flux applies all of them from the
promoted artifact. A PR that adds or removes a k8s entry therefore names `flux` among the tags
the landing applies. The operator accepts that unattended apply.

## What a takeover strips

Flux's first apply of a tag takes over every live object the tag renders. Before each apply,
`kustomize-controller` hands the fields of four managers to its own Apply entry: `kubectl` as
Apply, and `kubectl`, `before-first-apply` and `kustomize-controller` as Update. It matches each
name as a prefix, so `kubectl-client-side-apply`, `kubectl-rollout`, `kubectl-patch` and
`kubectl-annotate` all match. It skips an entry that sets `subresource`, such as `kubectl scale` on
`scale`. The apply that follows removes each handed-over field the render does not declare,
unless another manager also owns it. A server-side dry run never runs that cleanup, so no
dry-run diff shows the removal. speedtest's `kubectl-rollout` entry owns `restartedAt`, so its
takeover drops the annotation and the pod rolls once.

## A Flux-owned service stays Flux-owned

**The operator ruled on 2026-11-06 that a service does not move off Flux.** It stays Flux-owned,
or it retires through *Retiring a flux-owned service*. To recover from a bad role change, fix the
role forward. To stop the role's reconciliation meanwhile, use *Stopping one service:
`flux_suspend`*. The tag rule refuses a bundle that drops a tag while its role directory stays
(*The tag rule*). No `k8s/services.yml` key marks ownership, and no local script applies a k8s
entry.

## Reading Flux objects

Plain `kubectl` reads every Flux kind. The vendored ClusterRole `flux-view-flux-system`
aggregates into `view`, which the read-only identity binds. The operator accepted that
aggregation on 2026-10-12, and `tests/k8s/rbac/test_aggregated_clusterroles.py` fails a Flux
upgrade that widens it. To check the controllers after a deploy:

```bash
kubectl -n flux-system get deploy
uv run python scripts/diagnostics/probe.py health flux
```

## What Flux follows

The Kustomization `flux-deferred` applies these objects in `flux-system` from the `sync.yaml`
that the flux role's builder writes (`k8s/roles/flux/builder.py:sync`), after `flux` reads Ready, so the Flux CRDs exist:

- **The `OCIRepository` `homelab`** polls `oci://ghcr.io/danielh2018/homelab-manifests:prod`
  every 15 seconds, with no pull secret, so the package stays public. It verifies the cosign
  signature against the identity of the `promote` workflow on `refs/heads/master`, so an artifact
  anything else pushed is never applied.
- **The `OCIRepository` `last-good`** follows the `last-good` tag with the same `verify`
  block. No Kustomization reads it; the soak Job diffs against it.
- **The Kustomization `homelab`** is the root. It applies `./flux` from that artifact, with
  `prune: true`, `wait: false` and `deletionPolicy: Orphan`. Its inventory holds every
  Kustomization in `flux/`, `flux` and `flux-deferred` among them, so the root applies the
  Kustomization that applies the root.
- **The Provider `github-status` and the Alert `commit-status`** post a commit status with the
  context `flux/<kustomization>` on the commit the artifact carries. A Ready reconcile posts
  `success`, and an error event posts `failure`. `promote` reads each commit status only from
  the login `scripts/deploy_tools/forge.py:STATUS_AUTHORS` names for it. To rename the GitHub
  App that posts these, change its login there in the same PR, because a status from any other
  login reads as absent and `verify` waits for it.

- **The admission policy `flux-source-guard`** keeps both `OCIRepository` objects off an older
  bundle, as the next section says. It is in a file of its own, `admission-policy.yaml`.

### An older bundle is refused

A registry can answer a tag with data days old, and the old bundle's signature is valid. On
2026-12-31 GHCR did so for `prod`, and Flux applied the old bundle each time.

`publish` writes the number of commits on master at the bundle's commit into the manifest
annotation `io.homelab.position`. source-controller copies it into the `OCIRepository`'s status.
The API server refuses a status whose bundle has a lower position than the stored bundle or
than the one `last-good` stores. source-controller then keeps the stored bundle, Flux goes on
applying that one, and the next poll asks the registry again.

- **A reset passes.** `last-good`'s own commit is admitted at any position
  (`tests/k8s/flux/test_flux_source_guard.py::test_a_newer_bundle_and_a_reset_pass`).
- **A fault in the policy turns it off.** `failurePolicy: Ignore` admits an update on which an
  expression errors, so deploys go on without the guard. The API server refuses an expression
  that does not compile, so `flux-deferred` fails and `promote` resets to `last-good`.
- **The break-glass source is not judged,** because it has another URL.
- **Two older answers still pass.** One is `last-good`'s own bundle while a promotion is in its
  check, because it looks like a reset. The other is an answer to a source that stores no bundle
  while `last-good` stores none, as on a rebuilt cluster.
- **A refusal shows only in the log.** The `OCIRepository` stays Ready, and its Ready message
  names the refused digest. `status.artifact` names the bundle Flux applies. To read the
  refusals:

    ```bash
    uv run python scripts/diagnostics/probe.py loki-query '{namespace="flux-system"} |= "older bundle than the one Flux holds"' --since 1h
    ```

- **After a refusal the next poll comes later.** source-controller doubles its wait after each
  failed reconcile, from under a second to 15 minutes, and a success resets it. So a promotion
  right after a long wave can start late. To make it poll at once, the operator runs:

    ```bash
    sudo k3s kubectl -n flux-system annotate --overwrite ocirepository homelab reconcile.fluxcd.io/requestedAt="$(date +%s)"
    ```

`flux-deletion-drill.yml` proves these cases on the real controllers
(`scripts/deploy_tools/source_guard_drill.py:drill`).

A policy that refused every bundle would stop every deploy, the one that repairs it included.
To take the guard out, the operator deletes the binding. Flux creates it again when
`flux-deferred` next reconciles, so suspend `flux-deferred` first, as step 2 of *A broken sync
object* says, and resume it once the fix is live:

```bash
sudo k3s kubectl delete validatingadmissionpolicybinding flux-source-guard
```

### The sources are pinned

A renderer test pins the two `OCIRepository` objects' URL, `ref` and `verify` block to these values
(`scripts/renderer/tests/manifests/test_renderer_bootstrap_documents.py`), so a change to them fails CI
rather than cutting Flux off from its source. To stop all reconciliation, suspend the `OCIRepository` `homelab` by hand, as *Recovering
Flux by hand* says, with its resume beside it.

The signature drill applies `verify-drill` by hand, as *After each Flux upgrade, run the
signature drill* under *Upgrading Flux* says.

## Recovering Flux by hand

Flux applies its own controllers and sync objects, so a PR alone cannot fix a broken one: the
commit that fixes it reaches the cluster only through Flux. Every branch below is
**operator-only**, because it needs `sudo k3s kubectl`. Every suspend and every resume names
`--field-manager=homelab-operator`. That manager matches none of the managers
`kustomize-controller` cleans, so a suspend survives the reconcile of the Kustomization that
applies the suspended object (*A hand suspend uses its own field manager* under *Stopping one
service* below).

The two branches that apply by hand render at `last-good`'s commit. Read it, as
`<last-good SHA>`, from `last-good`'s manifest in GHCR. The `REVISION` column of this command
reads `master@sha1:<commit>`, and the SHA is the part after the last colon. Keep the filter,
because without it the command times out:

```bash
flux list artifacts oci://ghcr.io/danielh2018/homelab-manifests --filter-regex '^(prod|last-good)$'
```

While source-controller runs, the `OCIRepository` `last-good` reports the same revision:

```bash
kubectl -n flux-system get ocirepository last-good -o jsonpath='{.status.artifact.metadata.org\.opencontainers\.image\.revision}'
```

Then render the flux role at that commit, in a checkout of its own:

```bash
git worktree add --detach <dir> <last-good SHA>
cd <dir> && uv run python scripts/renderer/homelab_render.py cluster --out <out> --role flux
```

The components are `<out>/cluster/flux/components.yaml`, and the sync objects are
`<out>/cluster/flux-deferred/sync.yaml`.

### A broken controller upgrade

A release whose controllers do not run leaves the Kustomization `flux` applying the broken
components. The restored controller would re-apply them from `prod` at its next reconcile of
`flux`, so this branch has the same shape as *A broken sync object*, in this order:

1. Hold promotions, so no promotion moves `prod` past the reset. Read the hold first with
   `gh variable get DEPLOY_HOLD -R DanielH2018/server`. When it reads `none`, set it. When it
   holds a value already, leave it, because promotions are stopped and the reset checks the
   commit that the value names:

    ```bash
    gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server
    ```

2. Suspend `flux`. The suspend survives the root's reconcile. The source can still
   hold the broken revision's artifact after the reset, so without the suspend the restored
   `kustomize-controller` could apply the broken components again:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization flux --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
    ```

3. Dispatch the reset (*The reset input*):

    ```bash
    gh workflow run promote.yml -R DanielH2018/server --ref master -f reset_to_last_good=true
    ```

    If it refuses because a verification is in flight, cancel the run it names. A broken Flux
    posts no statuses, so waiting would last the whole derived verify timeout. That run's
    `settle` still runs: it writes `<T> unverified` over the reason from step 1 and resets
    `prod` itself. Read `last-good` again, then dispatch again:

    ```bash
    gh run cancel <run-id> -R DanielH2018/server
    ```

4. Apply the components rendered at `last-good`, for the reasons *A broken sync object*
   gives:

    ```bash
    sudo k3s kubectl apply --server-side --force-conflicts --field-manager=kubectl -f <out>/cluster/flux/components.yaml
    ```

5. Wait until the controllers are Ready and the `OCIRepository`'s
   `org.opencontainers.image.revision` key reads `master@sha1:<last-good SHA>`, as Branch 1's
   step 3 in `docs/recovery/drills/volume-snapshot-drills.md` reads it. A broken source-controller cannot
   report before step 4, so this wait comes after the apply:

    ```bash
    kubectl -n flux-system rollout status deployment/source-controller --timeout=300s
    kubectl -n flux-system rollout status deployment/kustomize-controller --timeout=300s
    kubectl -n flux-system rollout status deployment/notification-controller --timeout=300s
    kubectl -n flux-system get ocirepository homelab -o jsonpath='{.status.artifact.metadata.org\.opencontainers\.image\.revision}'
    ```

6. Resume `flux` with the same patch and `false`:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization flux --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":false}}'
    ```

    Then revert the upgrade and clear the hold, by the steps for a standing hold under
    [Undo a change](#undo-a-change).

### Stopping everything

Suspend the `OCIRepository` `homelab`. Every Kustomization reads its revision from that one
source, so none gets a new revision. Each still corrects drift at its interval against the
revision it holds. Suspending the root alone would not stop anything, because each child
reconciles its own source revision. This hand suspend is the only stop:

```bash
sudo k3s kubectl -n flux-system patch ocirepository homelab --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
```

The resume is the same patch with `false`:

```bash
sudo k3s kubectl -n flux-system patch ocirepository homelab --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":false}}'
```

While the source is suspended no Kustomization posts a status, so a promotion in that time
times out in `verify`. Set `DEPLOY_HOLD` first when a merge may land meanwhile, as *A hand
suspend uses its own field manager* says.

### A broken sync object

A sync object the render broke, such as the `OCIRepository`'s URL or `ref`, leaves Flux unable
to fetch the commit that fixes it. In this order:

1. Hold promotions, so no promotion moves `prod` past the reset:

    ```bash
    gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server
    ```

2. Suspend `flux-deferred`, which applies the sync objects:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization flux-deferred --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
    ```

3. Dispatch the reset. A refusal that names a verification in flight takes step 3's cancel in
   *A broken controller upgrade*:

    ```bash
    gh workflow run promote.yml -R DanielH2018/server --ref master -f reset_to_last_good=true
    ```

4. Apply the sync objects rendered at `last-good`:

    ```bash
    sudo k3s kubectl apply --server-side --force-conflicts --field-manager=kubectl -f <out>/cluster/flux-deferred/sync.yaml
    ```

5. Wait until the `OCIRepository` is Ready and its `org.opencontainers.image.revision` key reads
   `master@sha1:<last-good SHA>`:

    ```bash
    kubectl -n flux-system wait ocirepository/homelab --for=condition=Ready --timeout=300s
    kubectl -n flux-system get ocirepository homelab -o jsonpath='{.status.artifact.metadata.org\.opencontainers\.image\.revision}'
    ```

6. Resume `flux-deferred` with the same patch and `false`:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization flux-deferred --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":false}}'
    ```

    Then revert the broken change and clear the hold, by the steps for a standing hold under
    [Undo a change](#undo-a-change).

- **Why `--force-conflicts`.** `kustomize-controller`'s own Apply entry owns every field of the
  sync objects. A server-side apply by another manager that sets a different value on an
  owned field is refused as a conflict unless it is forced. The broken fields, such as the
  `OCIRepository`'s URL or `ref`, are exactly those fields.
- **Why the manager `kubectl`.** The apply names that manager explicitly, so the Apply entry
  it creates matches the cleanup's `kubectl` (Apply) entry by construction rather than by
  kubectl's default. Upstream's comment on that entry reads "to undo changes made with
  'kubectl apply --server-side --force-conflicts'" and matches this apply, so Flux's cleanup
  takes those fields back at `flux-deferred`'s first reconcile after the resume. Under
  `homelab-operator`, an Apply
  owner would stay on every field, and a later commit that removed one would never take
  effect.

The `recovery-*` rows of `tests/repo/census_rows/test_runbook_rules.py` fail this section on a suspend
or a resume without `--field-manager=homelab-operator`, on a server-side apply without
`--force-conflicts`, and on a hand-apply branch whose apply precedes its `DEPLOY_HOLD` step.

## Bootstrapping Flux on a rebuilt cluster

This section owns the cluster's order, from the Flux install to the root Kustomization. No
local script installs Flux or applies the flux tag.
`docs/recovery/longhorn-disaster-recovery.md`, `docs/recovery/break-glass.md` and `docs/recovery/k3s-etcd-restore.md` link
here rather than keep an order of their own. The steps before it, from a blank machine to a
running k3s, are *Rebuilding daniel-box* in `docs/deploy/host-packages.md`, and *Scenario: total loss,
from the kit alone* in `docs/recovery/break-glass.md` puts the pages in order. Every step is **operator-only**. The
`fresh-cluster` case of `.github/workflows/flux-deletion-drill.yml` rehearses this order on a throwaway
kind cluster, with fixture tags and a stand-in for the restores. It creates `sops-age` after step 6
rather than at step 4, to show that the closure cannot decrypt without it.

**Before step 1**, three things are in place: k3s is installed, `cluster-base` is applied under
`kustomize-controller`'s field manager, and the read-only token exists.

```bash
uv run python scripts/renderer/homelab_render.py cluster --out <out> --role cluster-base
sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -k <out>/cluster/cluster-base
sudo systemctl restart homelab-k3s-kubeconfig.service
```

The `homelab` Namespace and its LimitRange come from the shared kind `homelab-namespace`, which
step 6 applies.

The `gh` commands below need a GitHub login. On a rebuilt daniel-box, run `gh auth login` before
step 1, or run them from another logged-in machine.

1. Confirm that `prod`'s `longhorn-backup` render arms both backup targets, from a checkout of
   `prod`'s commit (step 2 reads it):

    ```bash
    grep -E '^k3s_longhorn_(backup|r2)_armed:' k8s/roles/longhorn-backup/defaults/main.yml
    ```

    If an arm PR must merge, it merges and promotes now, and the hold its verify leaves is
    cleared in step 9. The DR hold from the break-glass scenario would stop that promotion, so set
    the hold to `none` for it.

2. Settle the hold, then choose the revision. The root applies whatever `prod` names and
   adopts what the operator applied by hand, so every document below is rendered at `prod`'s
   commit. A reset moves `prod`, so the hold comes first. Read it with
   `gh variable get DEPLOY_HOLD -R DanielH2018/server`:
    - **The DR hold** (`dr-restore`), which the first step of the break-glass scenario sets. Wait
      until no run of the `promote` workflow is queued or in progress, then go on.
    - **No hold.** When it reads `none`, wait until no run of the `promote` workflow is
      queued or in progress. Then set the DR hold with
      `gh variable set DEPLOY_HOLD --body dr-restore -R DanielH2018/server`. Without it, a
      merge during the restores would promote. Its `verify` would time out, because no
      Kustomization can post before step 9, and the failure path would reset `prod`. The
      `OCIRepository` would then serve a commit other than the one rendered here.
    - **A hold that step 1 did not leave.** A promotion failed or timed out before the
      rebuild, so `prod` names `last-good` or the held revision R. The hold stays until step
      9, because it already stops `decide`. The operator may dispatch `reset_to_last_good`,
      which moves only a GHCR tag and makes `prod` name `last-good`'s commit, **only when no
      tag changed between `last-good` and `prod` is a snapshot role or a forward-only tag.**
      A tag has changed when its `own` digest in `digests.json` differs between the two
      bundles, or when only one bundle holds it (*Snapshot roles hold without a reset*, and
      *Forward-only tags*). A failure hold's post lists the changed tags and marks each
      snapshot role.
    - **The one exception** is the compatibility judgment that Branch 1 of
      `docs/recovery/drills/volume-snapshot-drills.md` already requires, recorded in the hold's thread before
      the dispatch. For a snapshot role, the operator records that the data R wrote suits
      `last-good`'s image. For a forward-only tag, the operator records that the downgrade is
      safe on a fresh cluster with the restored backups. Without that record, the render
      stays at the held `prod`.
    - **Why the rule.** Step 8 restores the newest backups, which R's image may already have
      written, and step 9's root applies whatever `prod` names. A reset across a changed
      snapshot role would apply `last-good`'s image onto data R may have migrated. The
      forward-only hold forbids a reset across a forward-only tag for the same reason.

    Once the hold is settled, read `prod`'s commit without the cluster, from `prod`'s manifest
    in GHCR. The `REVISION` column reads `master@sha1:<commit>`, and the SHA is the part after
    the last colon. Keep the filter, because without it the command times out:

    ```bash
    flux list artifacts oci://ghcr.io/danielh2018/homelab-manifests --filter-regex '^(prod|last-good)$'
    ```

    Render at that commit. Name every published tag with
    `--role`, as `promote`'s *Build the bundle* step does: a render without `--role` writes
    `cluster/` alone, and steps 6 and 9 need its `flux/` files.

    ```bash
    git worktree add --detach <dir> <prod SHA>
    cd <dir> && uv run python scripts/deploy_tools/promote.py published-tags | sed 's/^/--role /' | xargs uv run python scripts/renderer/homelab_render.py cluster --out <out>
    ```

    - **Offline branch.** When GitHub or GHCR cannot be reached, steps 1 and 2 cannot run.
      Follow [the break-glass scenario for that outage](../recovery/break-glass.md#scenario-github-ghcr-or-sigstore-is-unreachable)
      instead.

3. Apply the Flux components and wait for the three controllers. Apply only `components.yaml`
   by hand. The `flux` Kustomization applies the other files of `cluster/flux/` after step 9,
   with the `sops-age` key from step 4.

    ```bash
    sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -f <out>/cluster/flux/components.yaml
    sudo k3s kubectl -n flux-system rollout status deployment/source-controller --timeout=300s
    sudo k3s kubectl -n flux-system rollout status deployment/kustomize-controller --timeout=300s
    sudo k3s kubectl -n flux-system rollout status deployment/notification-controller --timeout=300s
    ```

4. Create `flux-system/sops-age` from the cluster age key in the password manager (item 10 of
   the recovery kit in `docs/recovery/break-glass.md`), then shred the file:

    ```bash
    sudo k3s kubectl -n flux-system create secret generic sops-age --from-file=age.agekey=<file>
    ```

5. From `cluster/flux-deferred/`, apply the `OCIRepository` `homelab` and nothing else. **The
   root Kustomization is withheld until step 9.** While it does not exist, nothing applies a
   stateful tag on its own, so no PVC is provisioned under a backed-up name. Step 8 applies a
   few tags by hand, once their claims exist.

    ```bash
    uv run python -c 'import sys, yaml; [d] = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d and d["kind"] == sys.argv[2] and d["metadata"]["name"] == "homelab"]; print(yaml.safe_dump(d))' <out>/cluster/flux-deferred/sync.yaml OCIRepository > <out>/ocirepository.yaml
    sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -f <out>/ocirepository.yaml
    sudo k3s kubectl -n flux-system wait ocirepository/homelab --for=condition=Ready --timeout=300s
    ```

6. Apply the child Kustomizations the restores need: the `flux/<tag>.yaml` of each plumbing
   tag (`cluster-base`, `metallb`, `coredns`, `longhorn` and `longhorn-backup`) and of every
   Kustomization in their `dependsOn` closure, `flux/cluster-vars.yaml` and
   `flux/homelab-namespace.yaml`. The closure never holds
   `flux-deferred` or the root, because `flux-deferred` applies the root.
   `scripts/renderer/tests/manifests/test_renderer_bootstrap_documents.py` fails a plumbing tag whose
   closure reaches either.

    ```bash
    sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -f <out>/flux/<tag>.yaml
    sudo k3s kubectl -n flux-system wait kustomization/<tag> --for=condition=Ready --timeout=600s
    ```

    Apply `flux/longhorn-reconcile.yaml` the same way. It is an extra tag, not a plumbing
    tag. Its hourly job gives each restored volume the backup group and target that its claim
    calls for. Without it, a restored weekly volume stays in the daily group and is backed up
    every night.

    Wait until each reads `Ready`. Then join the agent by
    [Rebuilding daniel-server](host-packages.md#rebuilding-daniel-server), and run the storage smoke
    test on daniel-box. Both need Longhorn:

    ```bash
    sudo .venv/bin/python -B scripts/diagnostics/storage_smoke.py
    ```

7. Wait for both targets to read available and for the first backupstore sync, as
   `docs/recovery/longhorn-disaster-recovery.md`'s step 3 says.

8. Run the DR gates, then restore each volume and create its PV and PVC, as that document's
   step 4 says:

    ```bash
    sudo .venv/bin/python -B scripts/deploy_tools/runbook_gates.py longhorn-dr
    ```

    **Start the core apps once every R2 volume has its claim**, before the B2 restores, which
    take days. Each backed-up claim of these apps is on R2. Apply their Kustomizations:

    ```bash
    uv run python -c 'import sys, yaml; print(yaml.safe_dump_all(d for f in sys.argv[1:] for d in yaml.safe_load_all(open(f)) if d and not d["metadata"]["name"].endswith("-verify")))' <out>/flux/{traefik-crds,crowdsec,traefik,authelia,pihole,mosquitto,zigbee2mqtt,home-assistant}.yaml > <out>/core-apps.yaml
    sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -f <out>/core-apps.yaml
    sudo k3s kubectl wait --for=condition=Ready -f <out>/core-apps.yaml --timeout=900s
    ```

    The command leaves out each `-verify` Kustomization, because its Job can fail before the
    rest of the cluster is up and Flux never re-runs a failed one. These apps run without the
    baseline network policies until the root applies them. Nobody has run this early start.

9. Apply the root Kustomization `homelab` from `cluster/flux-deferred/`. It applies every
   Kustomization at `prod` and adopts the ones step 6 applied, and the stateful tags bind the
   restored claims.

    **Before the apply**, copy the vault folder on each Obsidian device, because the root starts
    LiveSync.

    ```bash
    uv run python -c 'import sys, yaml; [d] = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d and d["kind"] == sys.argv[2] and d["metadata"]["name"] == "homelab"]; print(yaml.safe_dump(d))' <out>/cluster/flux-deferred/sync.yaml Kustomization > <out>/root.yaml
    sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -f <out>/root.yaml
    ```

    Then work through
    [After the restore, by hand](../recovery/longhorn-disaster-recovery.md#after-the-restore-by-hand),
    and give each restored B2 volume its second replica, as step 5 of that document says. When
    `/srv/media` was lost, `jellyfin-verify` fails until the list's media step is done.

    Once every status on `prod`'s commit reads `success`, clear the hold, whether step 1 left
    it, step 2 set the DR value or step 2 kept a failure hold:

    ```bash
    gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
    ```

    If a status fails, the hold stays, and the operator picks a branch by the revert
    runbook's *Choosing the branch* in `docs/recovery/drills/volume-snapshot-drills.md`.

Every hand apply in steps 3, 5, 6, 8 and 9 is
`sudo k3s kubectl apply --server-side --field-manager=kustomize-controller` on the rendered
file. That is the root's own field manager, so the root and the `flux` tag adopt each object
without a conflict.

The `bootstrap-*` rows of `tests/repo/census_rows/test_runbook_rules.py` fail this section when the
root's apply comes before the restore step, when a hand apply lacks
`--field-manager=kustomize-controller`, and when a step names `reset_to_last_good` without its
condition and the recorded exception.

### Why the root is withheld, not suspended

The root comes
from a hand apply of its render, which carries no `spec.suspend`. A root applied and then
suspended with the `homelab-operator` patch could reconcile between the two commands and
provision empty PVCs under the backed-up names. A root that does not exist cannot. Step 9's
apply is the resume.

## Stopping one service: `flux_suspend`

`flux_suspend: true` in a flux-owned role's `defaults/main.yml` stops all reconciliation of
that role. `k8s_autodeploy: false` is a different lever: it stops Renovate merging the
role's image bumps. A merged change
to a suspended role applies nothing until the resume, so the suspend is a temporary stop, and
three checks hold it there:

- **The gate.** `scripts/validate/render_diff_gates.py`'s arm 5 refuses a PR that changes the
  `own` digest of a tag `digests.json` marks `suspended` at both its base and its head. The
  same change passes in the PR that removes `flux_suspend`. The arm reads the `suspended`
  field, never the key, so a role that derives the key from another variable is covered too.
  A shared-template change whose render reaches a suspended tag waits for its resume.
- **The race.** Master's status-check rule is not strict, so a PR whose checks ran before the
  suspend merged can still merge after it. `promote.py decide` holds a revision R whose `own`
  digest differs from `last-good`'s for a tag suspended in both, and writes `DEPLOY_HOLD` as
  `<R> suspended-changed=<tag>`. The way out is a
  commit that reverts the change or resumes the tag, then the operator's clear. A clear
  without one holds again at the next `decide`. `probe.py landing` prints the cause beside
  `DEPLOY_HOLD`. The `promote` job posts the hold to the `discord_alert_webhook` channel from a
  step after Decide, which holds the webhook and no token.
- **`land-wait`.** `promote_lib/wait.py:land_wait` leaves a tag suspended at the merge commit out of
  the wait, and `land.sh` leaves it out of the health gate. When every tag it waits on is
  suspended, it ends with the verdict `suspended` rather than polling to `gave-up`, and
  `land.sh` prints `nothing-to-deploy` for it (`docs/deploy/landing/landing.md`).

- **What it renders.** `spec.suspend: true` on `<tag>` and on each of its `-deferred`,
  `-snapshot` and `-verify` Kustomizations, and `suspended: true` on the tag's object in
  `digests.json`. The value must be a literal `true` or `false`; a Jinja expression fails the render.
- **No `suspend: false`, anywhere.** The renderer writes `spec.suspend` only when it is true.
  `kustomize-controller` applies with forced ownership, so a rendered `false` would take the
  field back from an operator's hand suspend. `suspension.suspend_false` fails the render on any
  Flux object in the bundle that sets it, a role template's included. The flux role's
  `sync.yaml` follows the same rule.
- **No edge to it.** Every `dependsOn` edge to a suspended Kustomization is dropped, and the
  annotation `homelab/suspended-deps` lists it (*Ordering: `dependsOn`*). Otherwise each
  dependent would wait on the suspended tag's revision until the resume.
- **Not expected by `verify`.** A suspended Kustomization never posts. `verify` leaves out
  every Kustomization of a tag that `digests.json` marks `suspended`, so a revision that
  changes it neither times out nor resets (*Verification*).
- **It takes hold only once `last-good` carries it.** A hold-and-reset applies `last-good`'s
  bundle, which un-suspends a role whose suspend landed after it. Land the suspend PR alone,
  then check that `probe.py landing` shows `last-good` at or past it.
- **It stops zot's cleanup of old images.** `zot-tagger` deletes no `keep-` tag while a
  Kustomization is off the last-good release, so zot's store grows until the resume.
- **The way back and the way to see it.** A PR that removes the key resumes the role.
  `probe.py landing` prints a `suspended (Flux):` line naming every suspended Kustomization
  and `OCIRepository`, the root included, with the field manager of each `spec.suspend`. A
  suspend from git reads as `kustomize-controller`'s, and a hand suspend as
  `homelab-operator`'s.

**A hand suspend uses its own field manager.** It is **operator-only**, because it needs the
k3s admin kubeconfig. To stop one service now:

1. Read the hold with `gh variable get DEPLOY_HOLD -R DanielH2018/server`. When it reads
   `none`, set it with `gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server`, and
   note the reason. When it holds a value already, leave it. A hand suspend is not in
   `digests.json`, so a revision that changes a hand-suspended tag times out `verify`.
    - **When GitHub cannot be reached**, skip this step and record the reason and the time in
      a local file on daniel-box. Steps 2 and 3 need only the LAN. Once the WAN returns, run
      this step's `gh variable set DEPLOY_HOLD` first, before any resume, because a queued
      `promote` run can start as soon as GitHub answers.
2. Suspend the tag:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization <tag> --type merge \
      --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
    ```

3. Scale the workload to zero, because a suspend stops nothing that runs:

    ```bash
    sudo k3s kubectl -n <ns> scale deployment/<app> --replicas=0
    ```

    For a StatefulSet, scale `statefulset/<app>`. The suspend keeps Flux from scaling it back.

4. To bring it back, first follow break-glass's *Before you clear `DEPLOY_HOLD` or resume a
   suspended tag* (`docs/recovery/break-glass.md`). The resume is step 2's command with `false`.

`homelab-operator` matches none of the managers `kustomize-controller` cleans, so the applier of
the suspended object leaves the field alone. kubectl's default manager, `kubectl-patch`, matches
the `kubectl` prefix, and the next reconcile would revert it.

## Publishing and promotion

The `promote` workflow, `.github/workflows/promote.yml`, starts on each push to master, beside
CI's own run. Its first job, `contexts`, works while CI runs and then waits up to 25 minutes for
the commit's green verdict (`scripts/deploy_tools/promote_lib/ci_contexts.py:ci_check`). Every job
that pushes, signs or moves a tag needs that job, so a commit without green CI publishes nothing.
A commit whose CI went red and then green on a re-run starts no promotion by itself: the next
merge promotes it, or a dispatch does. A landing of that commit ends `deferred` and prints the
dispatch. The workflow publishes the commit as the OCI artifact
`ghcr.io/danielh2018/homelab-manifests:sha-<commit>` and moves the tag `prod` to the newest
published master commit. The `OCIRepository` `homelab` follows `prod`. These are the main jobs
of a promotion, and the header of `.github/workflows/promote.yml` describes every job:

1. `contexts` checks out the triggering commit and refuses one that is not on master. It builds
   the bundle (*The bundle*), runs `promote.py check-bundle` over it, and scans it with
   gitleaks in its step `Scan the bundle for secrets`. Its last step waits for the commit's
   green CI. It holds read access only, and a refusal at any step pushes nothing. When the commit needs an image built, the jobs `images` and
   `render` do that work after it.
1. `publish` checks out no repository code. It pushes the bundle as `sha-<commit>` and signs
   it with cosign, under a certificate that names the workflow's own identity.
1. `promote` starts beside `publish`, so its setup overlaps the upload. It runs
   `promote.py decide`, read-only. `decide` first waits for this run's `publish` job, and ends as
   `error` when that job failed. It repeats a read of a bundle that fails for about half a
   minute, because it reads the registry right after the push
   (`scripts/deploy_tools/promote_lib/own_bundle.py:patient`). `decide` then walks master from its tip back to
   `prod`'s commit and takes the first commit that is published, signed and green in CI, and
   that loses no object without a declaration (*Removing an object on purpose*). A serial
   commit changes that order (*A serial commit deploys alone*). `decide` prints
   one line, `trigger=<sha> verdict=<verdict> target=<sha>`, where the verdict is
   `promote`, `held`, `current`, `deferred` or `error`. On `promote` it pulls `prod`'s bundle
   and the target's before anything moves, and hands both to `verify`. Its one write is
   `DEPLOY_HOLD`: the target's SHA when the target fails the forward-only gate
   (*Forward-only tags*), or `<sha> suspended-changed=<tags>` when it changes a suspended tag.
1. `tag` checks out no repository code. On the verdict `promote` it moves `prod` to
   `sha-<target>` and writes that digest to the repository variable `PROD_DIGEST`.
1. `verify` runs `promote.py verify <target>` with `contents: read` and `statuses: read`, and
   prints `good` or `failed` (*Verification*).
1. `settle` checks out no repository code. It moves `last-good` on `good`, and otherwise
   writes the hold and resets `prod`, unless the target changes a forward-only tag or gives a
   snapshot role a new version. Then it reads CI's green push runs on master, newest
   first. When the newest is for a commit newer than the target, `settle`
   dispatches `promote` again with `-f sha=<that commit>`. The job token makes the dispatch,
   under `actions: write`, which only `settle` and `reconcile` hold. A run whose `tag` found `prod`
   already moved promotes nothing, and this dispatch is what promotes its commit.

The repository variable `DEPLOY_HOLD` stops promotion. The value `none` means no hold, and any
other value holds, so a mistyped hold still holds. An empty or missing variable makes `decide`
print `error`, and no tag moves. [A held or failed deploy](#a-held-or-failed-deploy) has the
commands that set and clear a hold.

The `block-footguns` hook (`.claude/hooks/_deploy_plane_rule.py`) treats each write differently:

- **Setting a hold** stops promotion, so an agent session may run it without asking. Read the
  variable first: a set over a standing hold replaces the SHA and names it records, which
  `land.sh` and the reset check read.
- **Clearing a hold** raises no prompt either. A session clears one through
  `land.sh --clear-deploy-hold`, which checks it ([Clearing a hold](#clearing-a-hold)).
- **Writing `PROD_DIGEST`** raises a permission prompt.
- **Moving a tag** is denied outright.

Reading either variable with `gh variable get` stays allowed.

A dispatch from master with the input `sha` publishes that commit. `decide` still promotes the
newest eligible commit on master, so a dispatch with an old SHA is not a rollback. `contexts`
refuses the SHA unless it is on `origin/master`, and waits for its green CI as it does for a push.

A dispatch of the workflow from master with the input `verify_drill` pushes the bundle
unsigned to the tag `verify-drill`, for the flux role's signature drill. It skips `promote`
and `tag`, so it never moves `prod`. The drill push carries the annotation
`io.homelab.verify-drill=true`, so its digest differs from the signed `sha-<commit>` digest of
the same commit. Without it, the drill tag points at a signed digest and verifies. The
dispatch then runs `cosign verify` on the drill digest under `promote`'s identity, and the
run fails if the verification succeeds.

## Verification

After `tag` moves `prod` to a commit T, `verify` waits for the commit statuses that
notification-controller posts on T, one per Kustomization.
`scripts/deploy_tools/promote_lib/verify_promotion.py` holds the rules.

- **What it expects.** `flux/homelab`, plus `flux/<name>` for every name T changes and every
  Kustomization that depends on one (`scripts/deploy_tools/changed_set.py`). A set that holds a
  tag also holds `soak`. A suspended Kustomization is left out. A failure of a name T did not
  change never holds, and the Flux alerts page it instead.
- **After a hold that left `prod` on a failed commit.** `verify` also expects every name whose own
  files changed since `last-good`, because the soak waits for those. A service the failed commit
  broke therefore fails each promotion once Flux posts its failure, until a commit repairs it.
- **The verdict.** Every expected status `success` is `good`. Any `failure` or `error` is
  `failed`. A status that is still missing or `pending` at the timeout is `failed` too, less the
  missing ones below.
- **A status that never arrives.** Flux posts each status once, and drops it when GitHub refuses
  it. `flux/soak` stands in for a missing one, because the soak Job reads the Kustomizations in
  the cluster. When `flux/soak` itself is the one lost, `verify` waits for the Kustomization's
  next reconcile, up to 30 minutes.
- **Only this promotion's statuses count.** `verify` ignores a status older than the move of
  `prod`. Flux posts nothing for a result that repeats its newest status on a commit, so before
  a second promotion of T, `tag` posts `pending` for every `flux/` status on T.
- **Superseded.** When `prod` names another digest, a later run moved it, and `verify` prints
  `superseded` and writes nothing. GHCR has answered 404 for a tag that exists, so every job
  reads an absent tag again before it acts on it.
- **Provisional failures.** While Longhorn upgrades, a failure of any other name can still turn
  into a success (`storage_rollout.py`). The same holds for `flux` and `soak` while
  `kustomize-controller` upgrades (`controller_rollout.py`).
- **Excused dependents.** A dependent whose own files changed neither in T nor since `last-good`,
  and whose status read `failure` before the move, is logged as `excused <name>`.

`settle` then applies the verdict. `good` tags the bundle `last-good`. Anything else writes one of
the holds under *Clearing a hold*. For `failed=` and `unverified` it then resets `prod` to
`last-good`. For `stateful=` and for a commit alone it leaves `prod` on T and tags T `held`.

**Every move of `prod` writes `PROD_DIGEST`**: `tag` on a promotion, `settle` on a reset and
`reset-move` on a hand reset. `ProdMovedOutsidePromote` pages on a mismatch.

**A verification in flight blocks the next one.**

- While `prod` and `last-good` differ and `prod` is not the `held` digest, `decide` waits, for up
  to 350 minutes, and then ends as `current`. That commit waits for the next merge, a manual
  dispatch or the window-end dispatch.
- `tag` moves `prod` only while it still names the digest `decide` read and `DEPLOY_HOLD` still
  reads `none`. `settle` writes nothing once a later run has moved `prod`.
- `verify` and `settle` join no concurrency group, because GitHub would drop a pending `settle`
  with its hold unwritten.
- With `promote.SUPERSEDE` on, `decide` may promote T over a verification of P instead of
  waiting, under the conditions in `scripts/deploy_tools/promote_lib/supersede.py`. T's
  verification then covers P's changes too. One window stays open by decision: `settle` reads
  `prod` and then writes, so a P that fails as T's `tag` moves `prod` can still reset it.

### A serial commit deploys alone

**A serial commit deploys alone.** A serial commit changes the role of a forward-only pin,
the `flux` role, a secret's file or the service list
(`scripts/deploy_tools/promote_lib/serial.py:is_serial`). Its failure is hard to undo or reaches
every service, so its verdict covers no other change:

- `decide` promotes the commits that merged before it, then the serial commit, then the ones that
  merged after. Each is a promotion of its own, and `settle` dispatches the next.
- When the newest commit before it changes no deploy tag against `prod`, `decide` promotes none
  of them on their own. An older one would deploy a change that a later commit undid.
- When a commit before it still has CI running or no bundle, `decide` waits up to 10 minutes for
  it (`serial.py:ISOLATE_WAIT_S`). After that, or when that commit's CI is red, the serial commit
  deploys with it, and `decide` prints which commits it carries.
- A serial commit shares no verification through a superseding promotion either, unless the
  other commit changes no deploy tag.
- Once a waiting commit's own promotion has failed, no commit deploys alone until `prod` passes
  it. The same holds when the failed commit is the one `prod` names, because a hold can leave it
  there. `decide` reads the failure from the commit's `homelab/promote-verdict` status and
  promotes the newest eligible commit, because the fix merged after the commit it repairs.

### A promotion that never settles

A run that ends without its `settle` job leaves `prod` and `last-good` apart, so every later run
reports `current`, and `PromotionStalled` pages. Once that has lasted 10 minutes
(`LOST_SETTLE_S`), `decide` names the lost run, and the same run's `reconcile` job finishes it
from the `homelab/promote-verdict` status that the lost run posted on `prod`'s commit:

- **`success`** moves `last-good`, then dispatches a run for master's newest green commit.
- **`failure`** writes the hold `settle` would have written, unless a hold already stands. It
  writes `<commit> stateful=unverified`, `<commit>` alone or `<commit> unverified`. It never
  resets `prod`, so after `<commit> unverified` the operator dispatches *The reset input*.
- **No status** takes the form from the roles the commit changes, and writes the same three
  values.

A failed read writes nothing and fails the job, and the next run names the state again. For a
`reconcile` that keeps failing, `decide`'s reason prints the two operator-only commands.

### Forward-only tags

Longhorn supports no downgrade, and MetalLB's CRDs carry a conversion webhook, so a reset of
`prod` would apply the older version over upgraded objects. A role that sets
`flux_forward_only: true` in its defaults is a forward-only tag. A failed change to one leaves
`prod` on the commit and holds as that commit alone
(`scripts/deploy_tools/promote_lib/forward_only.py`).

`decide` also refuses to move to a bump of `k3s_longhorn_version` or `k3s_metallb_version` whose
PR head lacks a `homelab/upgrade-gates` status at most six hours old, which `land.sh` posts. It
refuses two bumps of one pin in one move, and a Longhorn jump of more than one minor release. The
way out is **operator-only**: fix forward through a PR, run `land.sh --regate <pr>` for each bump
the hold names, then clear the hold. For a failed Longhorn bump, the recovery is
`docs/recovery/longhorn-disaster-recovery.md`, never a revert.

### Plumbing tags are never pruned

A role whose loss is an outage sets `flux_prune: false` in its defaults, so a render that drops an
object, or the whole tag, leaves it serving. A dropped RecurringJob therefore keeps running with
its own `retain`. The PR that removes an object names it and carries its **operator-only**
delete. The publish fails when a member that
`scripts/deploy_tools/bundle_census.py:NAMED_MEMBERS` lists drops. Nothing reports any other
dropped object, except that `scripts/dev/vendor_manifest.py` prints each object a refreshed
vendored file lacks.

### Snapshot roles hold without a reset

A reset after a failed update would put the old image on data the failed image may have migrated.
`promote` runs in CI and cannot reach Longhorn. So a failed revision that gives a snapshot role a
new version holds without a reset (`scripts/deploy_tools/promote_lib/stateful.py`). One that changes
only the role's settings is reset, because the same version reads the same data. The operator ruled
on 2026-10-17 that any change to a snapshot role holds, and approved this narrower form on
2026-12-31.

- **A snapshot role** is a tag that renders a `<tag>-snapshot` Job. It counts when its data version
  differs between the commit's bundle and `last-good`'s.
- **The data version** is every image its workloads run, every claim it renders or snapshots, and its
  `homelab/data-version` annotation. The annotation names a version that no image names, such as
  Jellyfin's plugins.
- **What it cannot tell counts too.** A role that `last-good` lacks counts, and so does every snapshot
  role when `last-good`'s bundle cannot be read.
- **A new version is enough.** A revision that gives sonarr a new image and breaks traefik holds
  without a reset too, and traefik stays broken until the operator acts.
- **The hold** reads `<commit> stateful=<names>`, with `unverified` when `verify` named nothing.
  It wins over the forward-only form.
- **The post.** `promote.py hold` sends it to the Discord alert channel. It names every changed
  tag and failed name, and prints the revert commands for each role in `stateful`.
- **The way out** is **operator-only**:
  [the revert runbook](../recovery/drills/volume-snapshot-drills.md), then a clear of
  `DEPLOY_HOLD`.

### No promotion runs into the weekly reboot

A promotion that verifies across the reboot would hold, because the reboot kills the soak Job
and fires critical rules. `scripts/deploy_tools/promote_lib/reboot_window.py` holds the rules.

- The window opens T's own verify timeout before the reboot and closes when the reboot's alert
  mute ends. At the committed schedule it closes at 08:15 UTC on Sunday.
- Inside it, `decide` ends as `deferred` and moves nothing. `land.sh` waits past it.
- `homelab-promote-window-end.timer` on daniel-box dispatches `promote` when the window ends.
  When the dispatch fails twice, the commits wait for the next merge, and `PromotionStalled`
  pages after two hours.

### The timeout follows the chain

`scripts/deploy_tools/chained_timeout.py:promote_timeout` derives `verify`'s wait from the bundle
and the changed set. It sums the longest `dependsOn` path to a changed name, the time changed
names queue behind the `kustomize-controller` workers, the soak's own wait, the
`OCIRepository`'s 15-second interval and the largest `retryInterval`. A change to one tag
with no dependents waits about 22 minutes, plus the soak. The flux role sets `--concurrent` to
`k8s_rollout_batch_width` plus one worker for the soak.

The wait is capped at 5.5 hours, `promotion_window.VERIFY_CAP_S`, and three limits are sized
from the cap:

| Limit | Value | Why |
|---|---|---|
| `verify`'s `timeout-minutes` | 335 | above the 330-minute cap plus one poll |
| `decide`'s wait on a run in flight, `IN_FLIGHT_WAIT_S` | 350 minutes | `verify`'s 335 and `settle`'s 5, plus 10 for runner queueing |
| the `promote` job's `timeout-minutes` | 360 | above the wait, and GitHub's limit for a hosted job |

## The bundle

The bundle is the package of rendered files that Flux applies. It holds the deploy tags of every
entry in `k8s/services.yml`, which `promote.py published-tags` prints. A list without `coredns`,
`longhorn`, `metallb` or `traefik` publishes nothing (`bundle_census.py:PUBLISH_FLOOR`). CI
renders it in placeholder mode (`docs/deploy/homelab-render.md`, *Placeholder mode*), so it holds
no plaintext secret. The composite action `.github/actions/render-bundle` renders, checks, scans
and uploads it.

- `cluster/<tag>/` holds a tag's manifests, and `flux/<tag>.yaml` holds its Kustomizations. The
  Kustomization `<tag>` sets `prune: true` and `wait: true`.
- The per-tag Kustomizations follow `<tag>` in that file, in the order
  `scripts/lib/tag_kinds.py:TAG_KINDS` gives: `-deferred`, `-snapshot`, `-prepull`, `-precheck`
  and `-verify`.
- `<tag>`, `-snapshot`, `-prepull`, `-precheck` and `-verify` take the default deletion policy
  (`scripts/lib/tag_kinds.py:TagKind`), so removing one deletes its objects. Every other
  Kustomization sets `deletionPolicy: Orphan`, `flux` included, so deleting `flux` never deletes
  the Flux CRDs.
- `digests.json`, `images/digests.json` and the shared kinds, such as `cluster-vars` and `soak`,
  complete it.

Each file below holds the rules of one part.

| Part | File that owns its rules |
|---|---|
| Layout, `digests.json`, shared kinds, reserved names | `scripts/renderer/renderer_lib/bundle.py` |
| `dependsOn` | `scripts/renderer/renderer_lib/ordering.py` |
| `checksum/restart` | `scripts/renderer/renderer_lib/restart.py` |
| Placeholders, and what a render refuses | `scripts/renderer/renderer_lib/placeholders.py`, `secret_checks.py` |
| Secrets that ship whole | `scripts/renderer/renderer_lib/sops_entries.py` |
| The `homelab` Namespace | `scripts/renderer/renderer_lib/namespace.py` |
| Publish census, tag rule, publish gates | `scripts/deploy_tools/bundle_census.py`, `tag_rule.py`, `bundle_gates.py` |
| Reuse of built image digests | `scripts/deploy_tools/promote_lib/known_digests.py` |
| Job rules and gate Jobs | `scripts/renderer/tests/_job_census.py`, `scripts/renderer/renderer_lib/cronjob_gate.py` |
| Pre-pull, snapshot and soak | `scripts/renderer/renderer_lib/prepull.py`, `snapshot.py`, `soak.py` |
| What the snapshot and soak Jobs do | `scripts/renderer/job_files/flux_snapshot.py`, `flux_soak.py` |

A role changes how its tag is built with these.

| Setting | Where | Effect |
|---|---|---|
| `flux_prune: false` | `defaults/main.yml` | `<tag>` is never pruned. `<tag>-deferred` still is. |
| `flux_suspend: true` | `defaults/main.yml` | Flux stops reconciling the role (*Stopping one service*). |
| `flux_forward_only: true` | `defaults/main.yml` | A failed change holds without a reset (*Forward-only tags*). |
| `flux_prepull_timeout`, `flux_prepull_workloads` | `defaults/main.yml` | A pre-pull Job, and the workloads it pulls for. |
| `k8s_autodeploy_snapshot_pvcs`, `flux_snapshot_migrators` | `defaults/main.yml` | A snapshot Job before each change, and whose image it records. |
| `flux_cronjob_gates` | `defaults/main.yml` | A copy of a CronJob runs as a gate Job in `<tag>-verify`. |
| `flux_verify_after` | `defaults/main.yml` | `<tag>-verify` also waits for another tag. |
| `flux_health_check_exprs` | `defaults/main.yml` | `spec.healthCheckExprs` on `<tag>`. |
| `render_sops_manifests` | `defaults/main.yml` | A Secret ships as its encrypted file (*Secrets that ship whole*). |
| `deferred(ctx)`, `verify(ctx)`, `precheck(ctx)` | `builder.py` | The `-deferred`, `-verify` and `-precheck` files. |
| `ROLLOUT_TIMEOUT` | `builder.py` | Replaces the default `timeout` of 10 minutes. |
| `NO_RESTART`, `OUTSIDE_SECRETS` | `builder.py` | Which workload never rolls on a config change, and another role's Secret this one reads. |
| `homelab/gate: schedule` | a CronJob annotation | The health gate waits for the schedule instead of a gate Job. |

### Which Kustomizations substitute

The renderer decides substitution per directory. A directory substitutes when its render holds a
secret placeholder (`placeholders.py`). Its Kustomization then gets `postBuild.substituteFrom`
and a `dependsOn` on `cluster-vars`. Any other directory gets neither, so a literal `${` reaches
the cluster as written.

### Ordering: `dependsOn`

The renderer generates every `dependsOn`, and no template writes one. A tag depends on the tags
it needs, on `cluster-vars` when it substitutes and on `homelab-namespace`. An edge to a
suspended tag is dropped, and the annotation `homelab/suspended-deps` lists it. A cycle fails the
render. An edge governs from the revision after the one that adds it, so a PR that adds an edge
does not also change the dependent's render.

### Restart triggers: `checksum/restart`

The renderer stamps `checksum/restart` on the pod template of each Deployment, DaemonSet and
StatefulSet that reads a ConfigMap or Secret of its own role. The value covers those objects and
the ciphertext of each secret they use, so a rotated key rolls every workload that reads it. A
comment or layout edit does not move the value, in a manifest or in an embedded `.yaml` or `.yml`
file. A comment edit in any other embedded file, such as a script, does move it. The
`checksum/config` annotation of some observability workloads hashes its ConfigMap as text, so a
comment edit there still rolls the pod (`k8s/roles/observability/CLAUDE.md`). A
builder opts a workload out with `NO_RESTART`, which needs a reason. A pod that names a Secret or
ConfigMap of another role fails
`scripts/renderer/tests/manifests/test_renderer_restart.py`, unless `OUTSIDE_SECRETS` lists it.

### Secrets that ship whole

Flux cannot substitute a value of several lines, or one that is all digits and stands alone in
its field. Such a secret has a file in SOPS's binary format, `secrets/values/<name>.sops.bin`,
and the role lists the Secret that holds it in `render_sops_manifests`. The renderer copies the
file byte for byte and adds a `secretGenerator`, and `kustomize-controller` decrypts it with
`sops-age`. It reads a field name that ends in `.json` as SOPS JSON, so the renderer refuses
such a name. CI's `sops-manifest-type-proof` job proves that each value arrives byte for byte.

### Shared kinds and reserved names

A shared kind is a Kustomization that belongs to no deploy tag, listed in `bundle.py:SHARED_KINDS`.
`cluster-vars` delivers the Secret `homelab-cluster-vars` from encrypted copies, and
`homelab-namespace` is the only writer of the `homelab` Namespace. A deploy tag cannot be named
`homelab`, `soak` or `homelab-namespace`, or end in a per-tag suffix.

### `digests.json`

The renderer maps each tag and shared kind to two digests. `own` covers `cluster/<name>/`.
`footprint` covers every file that counts for the name, and decides which names a promotion
waits on. A path that no rule claims counts as every name changed.

### The publish census

`promote.py check-bundle out` fails the render job before anything is pushed. It builds its list
of expected files from the service list and each role's settings, never from the render, so a
renderer bug cannot widen it. A missing, extra or misplaced Kustomization fails.

### The tag rule

`check-bundle --against-prod` compares the tags with those of the bundle at `prod`. It refuses
the publish when:

- a tag at `prod` is missing while its role directory stays;
- `flux` is missing;
- a missing tag's render at `prod` holds a PersistentVolume, so media-volume cannot be renamed or
  retired while it renders `media-data`;
- the pull of `prod` fails.

A refusal lasts until the tag returns or its role directory goes. Arm 6 of the render-diff gates
runs the same rule on a pull request.

### The publish gates

`bundle_gates.py` refuses a bundle with a placeholder that Flux would not substitute, or an
IngressRoute host that does not end in the published domain. Each refusal opens with the gate's
name.

### The Job census

A Job that Flux applies runs again whenever its object comes back, and a changed spec under the
same name fails the apply. So each Job's name ends in a digest of its spec, no Job sets a TTL,
and each runs one Python script from a mounted ConfigMap. `_job_census.py` holds these rules.

- **Fences.** A Job's pod is a caller like any other, so each fenced Service it dials needs a peer
  that admits the Job's labels. Land the peer before the Job. No test checks this.
- **A CronJob that a gate Job cannot copy is gated on its schedule**, as the restore drill is. It
  goes in `UNGATED_BY_DESIGN` in `tests/deploy/test_cronjob_only_roles_include_the_gate.py` and
  carries the annotation `homelab/gate: schedule`.

### The pre-pull Job

A `Recreate` Deployment stops its old pod before the new image is pulled, so a slow registry
would turn a large pull into an outage. A role that sets `flux_prepull_timeout` gets
`<tag>-prepull`, and `<tag>` depends on it, so the old pod serves through the pull.

- One Job runs per distinct placement of the tag's Deployments and StatefulSets, and copies its
  `nodeSelector`, affinity and `tolerations`. A workload that names no node by
  `kubernetes.io/hostname` fails the render.
- `flux_prepull_workloads` limits the Jobs to the workloads it names
  (`scripts/lib/k8s_roles.py:RoleDefaults.prepull_workloads`).
- The Job has no deadline, and it retries a failed pod three times. A pull that outlasts the
  Kustomization's `timeout` costs that revision its verdict, and the Job keeps pulling.
- Every image a Job pulls must carry `sh`.
- A node cordoned between the Job and the rollout sends the pod elsewhere, where the rollout pays
  the cold pull.

### The snapshot Job

A role that declares `k8s_autodeploy_snapshot_pvcs` gets `<tag>-snapshot`, which `<tag>` depends
on. Its Job's name carries the tag's `own` digest, so every change takes a snapshot before it
applies. `scripts/backup/volume_revert.py` finds these snapshots by `--sha <digest8>`.

- A volume whose newest `autodeploy-<tag>-` snapshot already carries that digest keeps it, and
  takes and prunes nothing.
- The Job resolves every claim before it creates any snapshot.
- It then creates each snapshot, waits for it to be ready and prunes the claim to
  `volume_snapshot_retain`, at least 3. The copy from before the app's last image change is kept
  (`k8s/roles/volume-snapshot/CLAUDE.md`).
- A snapshot of the same name that exists already fails the Job, which tries once more.
- A claim that the tag has never applied is skipped. A claim that the tag applied before and the
  cluster lacks fails the Job.
- The ServiceAccount `snapshot-<tag>` may create, read and delete Snapshots and read Volumes in
  `longhorn-system`, read the `<tag>` Kustomization, and read the claims' PVCs and every PV.

### The soak Job

Every bundle carries the shared kind `soak`. Its Job waits until every Kustomization that the
commit changed reads Ready, then watches the pods and alerts, and its exit is the `flux/soak`
status. It has no `dependsOn`, and it exits 1 once `homelab` moves off the commit.

- It waits 90 seconds past the last Ready, which the operator chose on 2026-12-25. The last
  Ready is the later of two times: when the last pod the commit created became Ready, and when
  the last Kustomization it changed directly became Ready.
- After the wait, it fails the commit when an alert that can fail it fires, and passes when none
  is pending. It stops waiting at the changed services' longest alert hold plus 90 seconds,
  counted from the last Ready. An alert still pending then does not fail the commit.
- A fault that is older than the commit does not fail it. The Job prints it as
  `soak: advisory:`. A dependent that was failing for 30 minutes before the commit counts as
  older. The soak fails a commit whose own changed Kustomization never reads Ready.
- To read why a soak failed, read the failed Job's termination message, its `failed-services:`
  line.

`flux_soak.py`, `soak_prior.py` and their `DECIDED:` markers hold the exact rules.

#### Ending a stuck soak

A soak that waits on a Kustomization runs until `--wait-seconds`, and `kustomize-controller`
holds every later promotion's `soak` behind it. The Job prints `soak: waiting for Ready at R:
<names>` to its log whenever the pending names change, so read the log first:

```bash
kubectl -n flux-system logs job/soak-<digest8>
```

A soak that prints `soak: waiting on pending: <alert> on <service>` is past its 90-second wait,
and its own limit ends it (*The soak Job*, above).

When a named Kustomization is broken, fix that. When you decide the wait cannot finish, ending
the Job is **operator-only**, because it needs `sudo k3s kubectl`:

```bash
sudo k3s kubectl -n flux-system delete pod -l job-name=soak-<digest8>
```

`backoffLimit: 0` then fails the Job, which ends the health check. The failure is a real
verdict on R: `flux/soak` posts `failure`, and `settle` acts on it as *Verification* describes,
the same as at the deadline. To go on, follow *Clearing a hold*.

## Removing an object on purpose

A render that drops a NetworkPolicy, an IngressRoute, a CronJob, a Service or an RBAC object
gets it pruned, and its Kustomization stays Ready, so `verify` passes. `promote.py decide`
therefore compares the objects in a candidate's `cluster/` with those in `prod`'s bundle. A
candidate that loses an object is eligible only when a commit in (`prod`, candidate] declares
it with a line of this form:

```text
Removes-Object: <kind>/<namespace>/<name>
```

- `<kind>` is the object's `kind`, such as `IngressRoute`.
- A cluster-scoped object leaves the namespace empty: `Removes-Object: ClusterRole//<name>`.
- The key is case-insensitive, and the line may sit anywhere in the commit message.
- A line declares an object when the two names agree with the trailing `-<digest8>` removed from
  each. `promote` pins a built image by its registry digest and the pull request's render does
  not, so a gate Job's name can end differently in each. One line with either name satisfies
  both checks.
- Put the line on any commit of the PR. When one does, `land.sh` sends the squash commit's
  body itself: every commit's message, then each line again as a trailer. The line therefore
  reaches master whatever the repository's squash default says. A merge outside `land.sh`
  that replaces the body, such as `gh pr merge --body`, drops it.
- A commit outside the range does not count, including `prod`'s own commit.
- A rename is not a removal. An object whose name, with the trailing `-<digest8>`
  removed, still renders in the candidate passes, as the soak Job and its ConfigMap do on
  every revision. `scripts/deploy_tools/object_loss.py` strips the suffix as
  `render_diff_gates.py` does at PR time.

`decide` skips an ineligible candidate with one stderr line per candidate, naming each
undeclared object, and weighs older ones. When every candidate loses an object, it prints
`current`, and the `PromotionStalled` alert pages after 2 hours. A later commit that carries the line
releases the walk.

An object whose whole Kustomization leaves the bundle counts like any other, because the default
deletion policy would delete it. So a tag that leaves with objects still in its render needs one
line per object.

The promote job checks out master with `fetch-depth: 0`, because `decide` reads these lines
with `git log` back to `prod`'s commit.

### The same check on the pull request

CI's render-diff gates, `scripts/validate/render_diff_gates.py`, refuse the PR before it
merges, so a removal never reaches `decide` undeclared. Its arm 3 renders the cluster at the
PR's base and head. It fails when a tag the base publishes loses an object of
any kind, or leaves the render whole, and no commit of the PR carries the `Removes-Object:` line for it. The failure line
names the exact line to add. Two removals pass without a line:

- **A rename by digest.** The renderer ends a Job's name in its spec digest and a script
  ConfigMap's name in its content digest, `-<8 hex digits>`. An object whose kind, namespace
  and name, with that suffix removed, still render in the head is renamed, not removed.
- **An object Flux never prunes.** An object labelled or annotated
  `kustomize.toolkit.fluxcd.io/prune: disabled` passes. The renderer stamps that label on claims;
  a claim rendered without it is pruned like any other object and needs the line.

A tag that leaves the render, because it lost its entry, is judged
like any other, so each object still in its base render needs a line. The arm reads the PR's own commits, which a squash merge need not copy, so it runs on pull
requests only. On master `decide` reads the same lines and applies both exemptions. The two
checks strip the suffix and read the prune exemption through `stem` and `prune_disabled` in
`scripts/deploy_tools/object_loss.py`, so they cannot judge the same drop differently.

## Retiring a flux-owned service

A flux-owned service retires through its own render, in this order:

1. **If the tag renders `<tag>-deferred`, a first PR empties its files.** This kind keeps
   `deletionPolicy: Orphan`, so its objects outlive a Kustomization that leaves the bundle.
   The builder's `deferred(ctx)` writes the kind's files. Keep the function and each file name
   it returns, and map each name to an empty list, such as
   `return {"networkpolicy-observability.yaml": []}`. The renderer writes a directory, and so
   a Kustomization, only for a kind that still has a file. The Kustomization then holds no
   object, and its inventory prune deletes the old ones. Deleting the function instead removes
   the Kustomization and leaves its objects behind. The PR also removes each alert rule,
   `netpol_from` peer and test entry that names a workload it stops rendering. The PR carries a
   `Removes-Object:` line for each object (*Removing an object on purpose*). A `NO_RESTART`
   entry that names an emptied workload goes too, because the renderer refuses a name with no
   workload in the render. `promote` must move `prod` to a commit that holds this PR, and the
   objects must read `NotFound`, before the next step.
   `scripts/validate/tests/renders/test_validate_cross_plane_retirement.py` renders the
   emptied form.
1. **If the entry has a `hostname`, an earlier PR sets `probe: false` on it in `k8s/services.yml`,
   and `promote` applies that PR before the next step.** The `observability` tag renders the probe
   target and the service's own tag renders its route, so a single PR that removes both can leave
   the probe running after the route is gone, which fires a false `IngressProbeFailed`
   (`scripts/renderer/template_filters/ingress_probes.py:ingress_probe_targets`,
   `tests/services/scraping/test_blackbox_ingress_targets.py::test_a_new_entry_gets_a_target_and_probe_false_removes_one`).
1. **The retiring PR removes the `containers_list` entry and the role.** It carries a
   `Removes-Object:` line for each object with no prune exemption in every directory the tag
   still renders: `cluster/<tag>/` and each suffixed kind, whose objects arm 3 counts for
   `<tag>`, including those `Orphan` keeps. The next bundle omits `flux/<tag>.yaml`, and the
   root prunes `<tag>`, whose finalizer deletes the objects of `cluster/<tag>/`. The Kustomization still exists
   when this PR merges, and the merge is what makes the root prune it. `land.sh` does not read
   the Kustomization before the merge.
   `<tag>-snapshot`, `<tag>-prepull`, `<tag>-precheck` and `<tag>-verify` need no first PR.
   All four take the default deletion policy, so the root's prune of each deletes its objects
   with it. The renderer derives the first two from the role's claims and defaults. A `-snapshot` directory holds a
   ServiceAccount, Roles, RoleBindings, a ClusterRole, a ClusterRoleBinding, a ConfigMap and
   a Job, and a `-prepull` directory holds a ConfigMap and Jobs. Each is named
   `snapshot-<tag>` or `prepull-<tag>`.
1. **Remove the service's router forward (operator-only).** When the service had its own forward
   from the internet, the operator deletes it in the router's settings. The same change removes
   the entry from the list in `docs/edge/external-dependencies.md`, *Router*.
1. **Delete the claim by hand (operator-only).** Prune never deletes a claim labelled
   `kustomize.toolkit.fluxcd.io/prune: disabled`, so the claim and its Longhorn volume
   outlive the retirement. Once the retiring PR is on master, and only when the data is no
   longer wanted, the operator deletes the claim with `sudo k3s kubectl delete pvc -n <namespace> <claim>`.
   The agent's ServiceAccount cannot run that write. The claim leaves the tier lists with the
   entry, and `longhorn-reconcile` leaves its volume in the group and on the target it had. A
   backed-up volume therefore stays on its schedule until the claim is deleted.
   `uv run python scripts/diagnostics/probe.py stray-claims` confirms the step: it exits 1
   naming each live claim that no role renders.

To rename a tag, retire the old tag and add the new one in one PR, which moves the role
directory. The service is down between the deletion and the re-creation: the old
Kustomization's finalizer deletes the objects, and the new Kustomization applies the same names
at its next reconcile. Prune-exempt kinds stay, and the new Kustomization adopts them.
`flux` is never renamed, because the tag rule refuses a bundle without it. media-volume cannot
be renamed while it renders `media-data`, because the tag rule also refuses a tag whose render
holds a PersistentVolume.

## Retention of old artifact versions

The `prune-artifacts` workflow, `.github/workflows/prune-artifacts.yml`, runs
`promote.py prune` once a day. It deletes a version of the artifact only when the version is
older than 14 days and is one of these:

- a version whose only tag is `sha-<commit>`, where the commit is a strict ancestor of
  `prod`'s commit, so no promotion can choose it again;
- an untagged version whose manifest has no `subject`, such as a `verify-drill` bundle that a
  later drill replaced;
- a signature of a digest that this run deletes or that the listing does not hold.

Every other version stays, however old. That covers the versions tagged `prod`, `last-good`,
`held`, `superseding`, `publishing` and `verify-drill`, and every `sha-<commit>` version whose commit descends from `prod`'s.

The signatures are why the rule reads manifests rather than ages. cosign v3 stores a
signature as a bundle, which is an untagged package version whose manifest `subject` names
the signed digest. On a registry without the OCI referrers API, cosign also
writes an index tagged `sha256-<hex>`, named after the signed digest. A prune that deleted
every untagged version past 14 days would strip the signature from `prod`. Every later
verification of that digest would then fail, and the deletion cannot be undone. So `prune`
deletes a bundle or an index only when the digest it signs is gone.

`prune` deletes nothing when `prod` does not exist, or when any listing, manifest or ancestry
read fails. A listing that does not hold `prod`'s or `last-good`'s version counts as a failed
read. After its deletes, `prune` runs `cosign verify` on `prod`'s digest, and on
`last-good`'s when that tag exists. A failed verify fails the run, so a wrong selection
shows as a red run on the day it happens. `prune` waits one second before each delete,
because GitHub rate-limits bursts of writes with a 403 that reads like a permission error.
`forge.py` sends a delete that GitHub answers with a 5xx again, up to three tries, ten
seconds apart (`scripts/deploy_tools/forge.py:DELETE_TRIES`). Any other failed delete ends
the loop, so no signature goes before the version it signs. The run's last line counts the versions it listed, the untagged ones among them, the untagged
versions whose manifest has a `subject`, and the versions it selected, deleted and verified.

A red run reaches the operator through one GitHub issue, titled
`Scheduled prune-artifacts run is red`. The workflow's `report` job runs
`scripts/dev/scheduled_report.py`, which opens the issue on a red run on master, comments on
it while the prune stays red, and closes it on the next green run. A dispatch on a branch
reports nothing.

If a run logs an HTTP 403, the operator grants this repository the Admin role in the package's
Actions access settings (**operator-only**). Until then the prune deletes nothing, which costs
storage only.

## Tokens

No agent token ever carries the `write:packages` scope. Only code-free jobs of `promote.yml`
write the registry, each under its own `GITHUB_TOKEN`: `publish` pushes and signs, `tag`,
`settle` and `reset-move` move `prod`, and `settle` and `reconcile` move `last-good`. The
`prune` job's `GITHUB_TOKEN` also holds `packages: write`, for its deletes. That job runs only master's copy of `promote.py`, because it refuses any ref but
`refs/heads/master`.

The repository secret `PROMOTE_TOKEN` is a fine-grained token with Variables read and write
on two repositories, `DanielH2018/server` and `DanielH2018/dotfiles`, and a 90-day expiry.
With it, `tag`, `settle` and `reset-move` write `PROD_DIGEST`, and `decide`, `settle` and
`reconcile` write `DEPLOY_HOLD`. It never
starts a run: `settle` dispatches the follow-up `promote` run with its own `GITHUB_TOKEN`
under `actions: write`, because a `workflow_dispatch` is the one event that token may start a
run with. The flux role's `CLAUDE.md` has its rotation steps, and the
rotation registry's `external-90d` tier is the one its SOPS copy belongs on.

The repository secret `DEPLOY_DISCORD_WEBHOOK` holds the value of the SOPS key
`discord_alert_webhook`, the homelab's Discord alert channel. Two jobs read it: `post`, for the
stateful hold's post, and `promote`, in its step that posts a `suspended-changed` hold. Neither
step carries a token that can write `DEPLOY_HOLD`. `promote.py` never
prints the URL, and a failed post names only the HTTP status. `docs/deploy/secret-rotation.md` has
the rotation step for the copy.

The SOPS keys `flux_github_app_id`, `flux_github_app_installation_id` and
`flux_github_app_private_key` are the credentials of a GitHub App with Commit statuses read
and write, installed on two repositories, `DanielH2018/server` and `DanielH2018/dotfiles`.
notification-controller posts statuses as that App, so the posts draw on the App's own rate
limit and never on the operator's 5,000 requests per hour. The keys live only in SOPS and
reach the cluster whole, in the Secret `flux-github-status`. The flux role's
`CLAUDE.md` has the rotation steps.

## Flux controller memory, measured

Each controller is limited to 1Gi. Its request, in
`k8s/roles/flux/defaults/main.yml:flux_controller_resources`, covers its peak working set:

| Controller | Request | 7-day peak working set on 2026-12-28 |
|---|---|---|
| `kustomize-controller` | 288Mi | 254.8Mi |
| `source-controller` | 160Mi | 131.9Mi |
| `notification-controller` | 128Mi | 110.9Mi |
