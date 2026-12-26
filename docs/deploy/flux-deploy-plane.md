# The Flux deploy plane

Flux's source controller, Kustomize controller and notification controller run in the
`flux-system` namespace. They follow the promoted artifact, and Flux applies every k8s service
from it, Flux itself included. No other path deploys a workload
on the cluster. The decision is
[ADR-0020](../adr/0020-flux-applies-the-cluster-from-a-promoted-artifact.md). A rebuilt cluster
gets Flux from *Bootstrapping Flux on a rebuilt cluster* below, and a broken Flux is
recovered by *Recovering Flux by hand*.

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
  `revision`, and on a Kustomization `content_digest` too. The controllers do not export this series themselves. A Kustomization's
  `revision` reads `status.lastAppliedOriginRevision`, so it carries `master@sha1:<sha>`, the
  field [contracts.md C6](../archive/contracts.md) names. An `OCIRepository`'s `revision` reads
  `status.artifact.revision`, the digest form. A Kustomization's `content_digest` reads the
  `homelab/content-digest` annotation, which the renderer stamps on each Kustomization `<tag>`
  with the tag's `own` digest from `digests.json`. A master commit that leaves the tag's
  directory unchanged keeps it, while `revision` moves on every commit (#5338). The config is a defaults variable,
  `observability_ksm_flux_resource_state`, passed to kube-state-metrics as one argument, so a
  change to it rolls kube-state-metrics.

**`suspended` is absent, not `"false"`, on an object Flux is reconciling.** kube-state-metrics
drops a label whose field is absent, and the renderer writes `spec.suspend` only when it is
true. A rule about suspension therefore matches `suspended="true"`.

**Series.** These counts were measured on 2026-10-13 at about 03:00Z, after D1.6 deployed
`observability` at 02:50:58Z:

- `count({job="flux"})` read 718 for the three controllers. Go runtime families (`go_*`) make
  up 459 of them, 153 per controller.
- `count({job="flux",__name__=~".+_bucket"})` returned no series, so the bucket drop holds.
- `count(gotk_resource_info)` read 2: the root Kustomization `homelab` and the
  `OCIRepository` `homelab`. Each promotion adds one short-lived series per object through
  the `revision` label, until the old series leaves the head block.

Both count against M1's fleet budget of 140,000 head series, which reads
`avg_over_time(prometheus_tsdb_head_series[7d])`. That average read 139,817.7 at the same
time. It held Flux for only those first minutes. With the 720 series in the whole window, it
projects to about 140,540, over the budget. The offset is the operator's decision
([#4808](https://github.com/DanielH2018/server/issues/4808)).

**The deploy's gaps.** D1.6 rolled Prometheus, through its config checksum, and
kube-state-metrics, through its new argument. Rule evaluation stopped for 4 minutes: the
Watchdog, which each evaluation writes to `ALERTS`, once a minute at the time, has a sample at
02:49:45Z and the next at 02:53:45Z, so three evaluations were missed. Scraping resumed sooner, because the
new pod scrapes before its rule manager starts. Prometheus's own `up{job="prometheus"}` has a
sample at 02:50:43Z and the next at 02:51:01Z. kube-state-metrics' `up` has a sample at
02:49:52Z and the next at 02:51:17Z, one missed 1-minute scrape. The M2 soak
([#4786](https://github.com/DanielH2018/server/issues/4786)) therefore has no alert
evaluations from 02:49:45Z to 02:53:45Z.

### The reconcile rate

**Every Kustomization reconciles once per promotion, not once per 10-minute interval.** They
all follow the one `OCIRepository` `homelab`. Each `promote` run pushes
`sha-<commit>` with the revision `master@sha1:<commit>`, so the digest changes even when the
bundle does not. When `prod` moves, the Kustomize controller reconciles every Kustomization, and
the reconcile restarts its 10-minute interval. The interval fires only when no promotion
lands within 10 minutes of the last one. This is accepted as a cost of the one-artifact
design. Flux reconciles every Kustomization whose source revision changes, and it has no
setting that skips a Kustomization whose path is unchanged. Scoping the reconciles would need
one source per tag. `verify` does not need the extra reconciles, because it expects statuses
only from T's changed set (*Verification*). For a Kustomization outside that set, the
reconcile is an apply that changes nothing.

**Dependency requeues add more reconcile attempts than the applies do.** When `prod` moves,
a Kustomization whose dependency has not yet applied the new revision reads
`DependencyNotReady`. It requeues every 10 seconds, the `--requeue-dependency` the flux role
sets, until the dependency is Ready (*The timeout follows the chain*). Each attempt patches the
Kustomization's status, but it builds nothing and applies nothing. The deepest chain ends
requeue most, and a Kustomization with no `dependsOn` never requeues. The requeues are
accepted too. A longer `--requeue-dependency` would cut them, but each `dependsOn` hop of
every rollout could then wait up to that longer interval. The role gives the controller a
2-CPU limit to pay for the short interval. The controller's throttled share is the share of its
CPU periods that hit the limit. If that share goes above 20% over a day, return the flag to 30
seconds. This prints the share, from 0 to 1:

```bash
uv run python scripts/diagnostics/probe.py metric \
  'sum(increase(container_cpu_cfs_throttled_periods_total{namespace="flux-system",pod=~"kustomize-controller.*",container="manager"}[1d])) / sum(increase(container_cpu_cfs_periods_total{namespace="flux-system",pod=~"kustomize-controller.*",container="manager"}[1d]))'
```

`chained_timeout.py` sizes `verify`'s wait from the same interval, and
`scripts/deploy_tools/tests/promote/test_chained_timeout.py` fails when it differs from the flag
the role renders.

The rate follows the merge rate on master, so it has no fixed value. One hour of
the Kustomize controller's log on 2026-11-14, from 07:51Z to 08:51Z, held 8 `prod` revisions.
The interval was 30 seconds in that hour:

- 1062 `Reconciliation finished` lines, about 8.5 per Kustomization: one per revision, plus
  one interval pass after a 10-minute gap.
- 1873 `Dependencies do not meet ready condition` lines, about 15 per Kustomization.
  `netpol-baseline-verify` logged 43 of them and each `<tag>-verify` about 28.
  `cluster-vars`, `cluster-base` and `homelab-namespace` logged none.

Over whole days the rate is lower. The `history` of the Kustomization `nut` counted 1137
reconciliations from 2026-11-02 to 2026-11-09, about 6.9 an hour, and 371 from 2026-11-12 to
2026-11-14, about 8.4 an hour.

To read the rate, use `gotk_reconcile_duration_seconds_count` from the `flux` scrape job. The
audit log does not carry it, because the audit policy drops the Kustomize controller's status
patches ([#8512](https://github.com/DanielH2018/server/issues/8512)). Loki does not carry it
either: the Alloy pods pipeline drops both log lines at info
(`k8s/roles/loki-homelab/CLAUDE.md`), so count them in `kubectl -n flux-system logs`. A full
reconcile and a
requeue each count once. Over the same hour,
`sum(increase(gotk_reconcile_duration_seconds_count{kind="Kustomization"}[1h]))` read 2952,
against 2935 for the two log lines together.

## Alerts

The `flux` rule group, `k8s/roles/observability/files/rules/flux.yaml`, pages through
M1's Alertmanager. Every rule carries `service="flux"`.

- **`FluxControllerDown`, critical.** Two rules share the name.
    - One fires when a controller's scrape has failed for 5 minutes.
      `ScrapeTargetDown{job="flux"}` reads the same failed scrape as a warning after 10
      minutes. An Alertmanager inhibit with `equal: [job, instance]` holds that warning
      while this rule fires, so one outage pages once
      ([#6654](https://github.com/DanielH2018/server/issues/6654)).
    - The other fires when a controller has had no scrape target for 5 minutes, or has been
      scraped with no `controller_runtime_reconcile_total` series. Pod discovery finds no
      target for a controller with no pod, so `ScrapeTargetDown` cannot see that loss. This rule
      carries no shadow label.
- **`FluxNotReady`, warning.** A Kustomization, or the `OCIRepository` `homelab`, has had a
  Ready condition other than `True` for 15 minutes. The rule names `homelab`, so the verify
  drill's `verify-drill`, which is meant to read Ready=False, never fires it. The `soak`
  Kustomization reads Ready=Unknown for as long as its Job runs, which passes 15 minutes on
  a busy revision, so the rule fires for `soak` only on Ready=False. The Job's deadline sits
  below the Kustomization's `timeout`, so a stuck soak ends Ready=False and fires it. The rule also
  fires when kube-state-metrics has been scraped for 15 minutes with no `gotk_resource_info`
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
      `verify="true"` ([contracts.md C7](../archive/contracts.md)), never reads it.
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

notification-controller's Discord alerts stay as a second channel beside these.
`k8s/roles/observability/tests/rules/flux.test.yaml` fires each rule and holds a
case one evaluation short of each hold. A lost `gotk_resource_info` leaves `FluxNotReady`'s
readiness arms and `FluxSuspended` quiet ([#4809](https://github.com/DanielH2018/server/issues/4809)).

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
  the reboot, until M2's mute ends.

The sixth, `homelab_deploy_read_timestamp_seconds`, is the epoch second the cycle read that
state. No rule reads it. The deploy page reads it beside
`homelab_deploy_unpromoted_age_seconds`, the age it dates
(`docs/deploy/landing/deploy-page.md`, *Needs attention*).

The seventh, `homelab_deploy_last_good_pushed_timestamp_seconds`, is the epoch second
`last-good`'s commit was pushed to master. No rule reads it either. The deploy page reads it
to clear a landing whose soak failed once a later soak passed past its merge. It has no
series while `last-good` does not exist or its commit is off the page of green runs the
exporter reads.

Every rule carries `service="deploy-pipeline"`. That value names no deploy tag, so no
`probe.py health` gate reads these alerts, and a standing hold cannot fail the `flux` role's
gate.

- **`DeployHoldActive`, warning.** A hold has stood for 15 minutes, so `promote` moves `prod`
  nowhere. Alertmanager repeats it every 24 hours while the hold stands, not every 6. Read
  the hold with `probe.py landing`, and clear it as *Clearing a hold* below says.
- **`PromotionStalled`, warning.** A green master commit that `prod` lacks went green more
  than 2 hours ago, and no hold stands. Either `promote` is not running, or its runs end
  without moving `prod`, such as a run that never settles and leaves every later run
  reporting `current`. Read the workflow's recent runs. A run that ended without its
  `settle` job is named in the next run's Decide step, and that run's `reconcile` job
  moves `last-good` or writes the hold (*Verification* below). After a move, `reconcile`
  dispatches a run for master's newest green commit, so that commit does not wait for the
  next merge. A hold silences this alert, because
  `DeployHoldActive` already pages that state. The reboot window silences it too, because
  `promote` defers inside it on purpose and the run dispatched at its end promotes. The alert
  stays quiet for 30 minutes after the window ends, which covers that run's build and verify.
- **`ProdMovedOutsidePromote`, critical.** `prod`'s digest has differed from `PROD_DIGEST` for
  15 minutes. `promote` writes `PROD_DIGEST` each time it moves `prod`, so either something
  else moved the tag, or `promote` moved it and the write failed. Flux follows `prod`, so
  production runs whatever the tag names now. The 15 minutes cover the gap between a move and
  its write, plus one exporter cycle.
- **`DeployPipelineExporterAbsent`, warning.** For 15 minutes, either the scrape job is gone
  from `prometheus.yml`, or monitor-bridge is scraped without one of the five gauges. A read
  that fails exports no series for what it feeds, never a 0, and so does a deleted variable
  or an empty token. monitor-bridge logs one `deploy-pipeline:` line each cycle naming the
  read that failed. A failed scrape of the job pages as `ScrapeTargetDown` since M6's batch A3,
  so this rule leaves that case alone.

`k8s/roles/observability/tests/rules/deploy-pipeline.test.yaml` fires each alert and
holds a case where each one stays silent.

## A `containers_list` change reaches Flux

The flux role reads `containers_list`, because each controller's priority class derives from
the `flux` entry's tier. So an added, removed or reordered entry changes the `flux` tag's
render, beside every other role that reads the list, and Flux applies all of them from the
promoted artifact. **HISTORY —** the GitOps deployer applied that list through its broad plane,
which `k8s_autodeploy: false` did not stop, and a failure in any of those roles wrote
`hold_sha` for the whole list.

A PR that adds or removes a k8s entry therefore names the tags the landing applies. For an
added or removed entry, `flux` is among them.
The operator accepted that unattended apply on 2026-10-12, for this role's first landing and
for later landings that reach `flux` as a reader.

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

To check a tag's render against the live API server before the merge, use
`scripts/validate/cluster_dry_run.py` (*Checking a k8s change before it merges* in
`docs/deploy/deploying.md`). It reports an apply that fails, such as one that changes a PVC's
immutable spec. It does not report the stripped fields.

## A Flux-owned service stays Flux-owned

**The operator ruled on 2026-11-06 that a service does not move off Flux.** A Flux-owned
service stays Flux-owned, or it retires through *Retiring a flux-owned service*. The ruling
ends the handback, the two-PR move off Flux that D2 planned as a rollback, and no procedure
for it exists.

To recover from a bad role change, fix the role forward. To stop the role's reconciliation
meanwhile, use *Stopping one service: `flux_suspend`*.

Three things hold the ruling on the tree:

- **The tag rule.** `scripts/deploy_tools/tag_rule.py:refusals` refuses a tag that leaves the
  bundle while its role directory stays. Arm 6 of the render-diff gates prints this on a pull
  request, and `promote.py check-bundle --against-prod` applies the same rule before any push:

  ```text
  arm 6: nut leaves the bundle while k8s/roles/nut/ stays. Restore its containers_list
  entry, or remove the role with it to retire the service (docs/deploy/flux-deploy-plane.md, *Retiring
  a flux-owned service*).
  ```

- **No ownership flag.** Every `k8s/services.yml` entry is Flux's, so no key marks one (H1.9).
- **No local path.** No local script applies a k8s entry: `promote` and Flux do, and
  `land.sh` gates the tags a PR changed.

## Reading Flux objects

The read-only identity that plain `kubectl` uses reads every Flux kind. The vendored
ClusterRole `flux-view-flux-system` carries the label
`rbac.authorization.k8s.io/aggregate-to-view`, so Kubernetes adds its `get`, `list` and
`watch` on six Flux API groups to `view`, which that identity binds. No change to
`k3s_readonly_crd_api_groups` is needed. The operator accepted the aggregation on 2026-10-12.

Two guards in `tests/k8s/rbac/test_aggregated_clusterroles.py` keep the grant from
widening unseen. Every ClusterRole that aggregates into `view`, `edit` or `admin` must be on
that module's allowlist with a reason. `flux-view-flux-system` must stay read-only on exactly
its six groups, so a Flux upgrade that widens it fails CI.

To check the controllers after a deploy, run `kubectl -n flux-system get deploy` and
`uv run python scripts/diagnostics/probe.py health flux`.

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
  `success`, and an error event posts `failure`.
- **The Provider `discord` and the Alert `deploy-errors`** post error events from every
  Kustomization and from the `OCIRepository` `homelab` to the `discord_alert_webhook` channel.

A renderer test pins the two `OCIRepository` objects' URL, `ref` and `verify` block to these values
(`scripts/renderer/tests/manifests/test_renderer_bootstrap_documents.py`), so a change to them fails CI
rather than cutting Flux off from its source. The renderer refuses `flux_sync_suspend: true`:
Flux would apply the suspend to its own source and could never fetch the commit that clears
it. To stop all reconciliation, suspend the `OCIRepository` `homelab` by hand, as *Recovering
Flux by hand* says, with its resume beside it.

The signature drill uses a lever. `flux_verify_drill: true` renders an `OCIRepository`
`verify-drill`, which follows the unsigned tag that a `verify_drill` dispatch of `promote`
pushes, and must read Ready=False with a verification error. It is not a source of
`deploy-errors`, so the drill posts nothing to Discord. Setting the lever back to `false`
drops the object from the render, and `flux-deferred`'s prune deletes it.

## Recovering Flux by hand

Flux applies its own controllers and sync objects (D5 step 29), so a broken one cannot be
fixed by a PR alone: the commit that fixes it reaches the cluster only through Flux. Every
branch below is **operator-only**, because it needs `sudo k3s kubectl`. Every suspend and
every resume names `--field-manager=homelab-operator`. That manager matches none of the
managers `kustomize-controller` cleans, so a suspend survives the reconcile of the Kustomization
that applies the suspended object (D5.1b, and *A hand suspend uses its own field manager*
under *Stopping one service* below).

The two branches that apply by hand render at `last-good`'s commit. Read it, as
`<last-good SHA>`, from the `org.opencontainers.image.revision` key of `last-good`'s manifest
in GHCR (C2). While source-controller runs, the `OCIRepository` `last-good` reports the same key:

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

1. Hold promotions, so no promotion moves `prod` past the reset:

    ```bash
    gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server
    ```

2. Suspend `flux`. The suspend survives the root's reconcile (D5.1b). The source can still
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

    Then land the revert of the upgrade, clear the hold and dispatch `promote`, by *Clearing
    a hold* under *Verification*:

    ```bash
    gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
    gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>
    ```

### Stopping everything

Suspend the `OCIRepository` `homelab`. Every Kustomization reads its revision from that one
source, so none gets a new revision. Each still corrects drift at its interval against the
revision it holds. Suspending the root alone would not stop anything, because each child
reconciles its own source revision. The renderer refuses `flux_sync_suspend: true`, because
Flux would apply that suspend to its own source and never fetch the commit that clears it, so
this hand suspend is the only stop:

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

    Then land the revert of the broken change, clear the hold and dispatch `promote`, as step 6
    of *A broken controller upgrade* does.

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
local script installs Flux or applies the flux tag (D5 step 29).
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
    cleared in step 9.

2. Settle the hold, then choose the revision. The root applies whatever `prod` names and
   adopts what the operator applied by hand, so every document below is rendered at `prod`'s
   commit. A reset moves `prod`, so the hold comes first. Read it with
   `gh variable get DEPLOY_HOLD -R DanielH2018/server`:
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

    Once the hold is settled, read `prod`'s commit without the cluster, from the
    `org.opencontainers.image.revision` key of `prod`'s manifest in GHCR (C2). Render at that
    commit, in placeholder mode, with `flux_verify_drill` false. Name every published tag with
    `--role`, as `promote`'s *Build the bundle* step does: a render without `--role` writes
    `cluster/` alone, and steps 6 and 9 need its `flux/` files.

    ```bash
    git worktree add --detach <dir> <prod SHA>
    cd <dir> && uv run python scripts/deploy_tools/promote.py published-tags | sed 's/^/--role /' | xargs uv run python scripts/renderer/homelab_render.py cluster --out <out>
    ```

    - **Offline branch.** When GitHub or GHCR cannot be reached, steps 1 and 2 cannot run.
      Follow C2's break-glass promotion instead; D6 owns that runbook and its order against
      steps 3 to 9.

3. Apply the Flux components and wait for the three controllers. `cluster/flux/secret.yaml`
   holds `${...}` placeholders, so it is not applied by hand: the `flux` Kustomization
   applies it with substitution once `cluster-vars` is up.

    ```bash
    sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -f <out>/cluster/flux/components.yaml
    sudo k3s kubectl -n flux-system rollout status deployment/source-controller --timeout=300s
    sudo k3s kubectl -n flux-system rollout status deployment/kustomize-controller --timeout=300s
    sudo k3s kubectl -n flux-system rollout status deployment/notification-controller --timeout=300s
    ```

4. Create `flux-system/sops-age` from the cluster age key in the password manager (item 10 of
   the recovery kit in `docs/recovery/break-glass.md`), with D3.0's command, then shred the file:

    ```bash
    sudo k3s kubectl -n flux-system create secret generic sops-age --from-file=age.agekey=<file>
    ```

5. From `cluster/flux-deferred/`, apply the `OCIRepository` `homelab` and nothing else. **The
   root Kustomization is withheld until step 9.** While it does not exist, nothing applies a
   stateful tag, so no PVC is provisioned under a backed-up name.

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

    Wait until each reads `Ready`. Then join the agent by
    [Rebuilding daniel-server](host-packages.md#rebuilding-daniel-server), and run the storage smoke
    test on daniel-box. Both need Longhorn:

    ```bash
    sudo .venv/bin/python -B scripts/diagnostics/storage_smoke.py
    ```

7. Force the backupstore sync and wait for both targets to read available, as
   `docs/recovery/longhorn-disaster-recovery.md`'s step 3 says.

8. Run the DR gates, then restore each volume and create its PV and PVC, as that document's
   step 4 says:

    ```bash
    sudo .venv/bin/python -B scripts/deploy_tools/runbook_gates.py longhorn-dr
    ```

9. Apply the root Kustomization `homelab` from `cluster/flux-deferred/`. It applies every
   Kustomization at `prod` and adopts the ones step 6 applied, and the stateful tags bind the
   restored claims.

    ```bash
    uv run python -c 'import sys, yaml; [d] = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d and d["kind"] == sys.argv[2] and d["metadata"]["name"] == "homelab"]; print(yaml.safe_dump(d))' <out>/cluster/flux-deferred/sync.yaml Kustomization > <out>/root.yaml
    sudo k3s kubectl apply --server-side --field-manager=kustomize-controller -f <out>/root.yaml
    ```

    Once every status on `prod`'s commit reads `success`, clear the hold, whether step 1 left
    it, step 2 set the DR value or step 2 kept a failure hold:

    ```bash
    gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
    ```

    If a status fails, the hold stays, and the operator picks a branch by the revert
    runbook's *Choosing the branch* in `docs/recovery/drills/volume-snapshot-drills.md`.

Every hand apply in steps 3, 5, 6 and 9 is
`sudo k3s kubectl apply --server-side --field-manager=kustomize-controller` on the rendered
file. That is the root's own field manager, so the root and the `flux` tag adopt each object
without a conflict.

The `bootstrap-*` rows of `tests/repo/census_rows/test_runbook_rules.py` fail this section when the
root's apply comes before the restore step, when a hand apply lacks
`--field-manager=kustomize-controller`, and when a step names `reset_to_last_good` without its
condition and the recorded exception. They also refuse, on any line of the section, fenced
lines included, the forms R4's PR 7b refused: a local deploy script, an `ansible-playbook` run, a hand suspend of the
root and the `flux_sync_suspend` key set to `true`.

### Why the root is withheld, not suspended

The root comes
from a hand apply of its render, which carries no `spec.suspend`: the renderer refuses a
suspended sync render, and it never renders `suspend: false` (D5.1b). A root applied and then
suspended with the `homelab-operator` patch could reconcile between the two commands and
provision empty PVCs under the backed-up names. A root that does not exist cannot. Step 9's
apply is the resume.

## Stopping one service: `flux_suspend`

`flux_suspend: true` in a flux-owned role's `defaults/main.yml` stops all reconciliation of
that role. `k8s_autodeploy: false` is a different lever: it stops Renovate merging the
role's image bumps. A merged change
to a suspended role applies nothing until the resume, so the suspend is a temporary stop, and
three checks hold it there (D5.1d):

- **The gate.** `scripts/validate/render_diff_gates.py`'s arm 5 refuses a PR that changes the
  `own` digest of a tag `digests.json` marks `suspended` at both its base and its head. The
  same change passes in the PR that removes `flux_suspend`. The arm reads the `suspended`
  field, never the key, so a role that derives the key from another variable is covered too.
  A shared-template change whose render reaches a suspended tag waits for its resume.
- **The race.** Master's status-check rule is not strict, so a PR whose checks ran before the
  suspend merged can still merge after it. `promote.py decide` holds a revision R whose `own`
  digest differs from `last-good`'s for a tag suspended in both, and writes `DEPLOY_HOLD` as
  `<R> suspended-changed=<tag>`. The revert rule never passes that form. The way out is a
  commit that reverts the change or resumes the tag, then the operator's clear. A clear
  without one holds again at the next `decide`. `probe.py landing` prints the cause beside
  `DEPLOY_HOLD`. The `promote` job posts the hold to the `discord_alert_webhook` channel from a
  step after Decide, which holds the webhook and no token.
- **`land-wait`.** `promote.py land-wait` leaves a tag suspended at the merge commit out of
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

1. Set the promotion hold with
   `gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server`, and note the reason.
   A hand suspend is not in `digests.json`, so a revision that changes a hand-suspended tag
   times out `verify`.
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

The `promote` workflow, `.github/workflows/promote.yml`, runs after each successful push run
of CI on master. It publishes the commit as the OCI artifact
`ghcr.io/danielh2018/homelab-manifests:sha-<commit>` and moves the tag `prod` to the newest
published master commit. The `OCIRepository` `homelab` follows `prod`. While no
`containers_list` entry was published, the bundle's root Kustomization is empty, so a
move changes nothing in the cluster but the commit Flux reports. These are the
main jobs of a promotion, and the header of `.github/workflows/promote.yml` describes every job:

1. `contexts` checks out the triggering commit and refuses one that is not on master. It builds
   the bundle (*The bundle*), runs `promote.py check-bundle` over it, and scans it with
   gitleaks in its step `Scan the bundle for secrets`. It holds read access only, and a refusal
   at any step pushes nothing. When the commit needs an image built, the jobs `images` and
   `render` do that work after it.
1. `publish` checks out no repository code. It pushes the bundle as `sha-<commit>` and signs
   it with cosign, under a certificate that names the workflow's own identity.
1. `promote` runs `promote.py decide`, read-only. `decide` walks master from its tip back to
   `prod`'s commit and takes the first commit that is published, signed and green in CI, and
   that loses no object without a declaration (*Removing an object on purpose*). A serial
   commit changes that order (*A serial commit deploys alone*). `decide` prints
   one line, `trigger=<sha> verdict=<verdict> target=<sha>`, where the verdict is
   `promote`, `held`, `current` or `error`. On `promote` it pulls `prod`'s bundle and the
   target's before anything moves, and hands both to `verify`. Its one write is
   `DEPLOY_HOLD`, set to the target's SHA when the target fails the forward-only gate
   (*Forward-only tags*).
1. `tag` checks out no repository code. On the verdict `promote` it moves `prod` to
   `sha-<target>` and writes that digest to the repository variable `PROD_DIGEST`.
1. `verify` runs `promote.py verify <target>` with `contents: read` and `statuses: read`, and
   prints `good` or `failed` (*Verification*).
1. `settle` checks out no repository code. It moves `last-good` on `good`, and otherwise
   writes the hold and resets `prod`, unless the target changes a forward-only tag. Then it reads CI's green push runs on master, newest
   first. When the newest is for a commit newer than the target, `settle`
   dispatches `promote` again with `-f sha=<that commit>`. The job token makes the dispatch,
   under `actions: write`, which only `settle` and `reconcile` hold. A run whose `tag` found `prod`
   already moved promotes nothing, and this dispatch is what promotes its commit.

The repository variable `DEPLOY_HOLD` stops promotion. The value `none` means no hold, and any
other value holds, so a mistyped hold still holds. An empty or missing variable makes `decide`
print `error`, and no tag moves. To set a hold, write a reason. To clear it, write `none`:

```bash
gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server
gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
```

The `block-footguns` hook (`.claude/hooks/_deploy_plane_rule.py`) treats each direction
differently:

- **Setting a hold** stops promotion, so an agent session may run it without asking. Read the
  variable first: a set over a standing hold replaces the SHA and names it records, which
  `settle` and the revert rule read.
- **Clearing a hold**, deleting the variable, and any `PROD_DIGEST` write raise a permission
  prompt. The operator approves the agent's command rather than typing it. A write whose value
  the hook cannot read, such as a `gh api` call or a body from stdin, prompts the same way.
- **Moving a tag** is denied outright.

Reading either variable with `gh variable get` stays allowed.

A dispatch from master with the input `sha` publishes and promotes from that commit rather
than master's tip. `contexts` refuses it unless it descends from `origin/master`, then re-reads
its CI through the check-runs API with `promote.py ci-verdict`, and refuses anything but
green. This is how a run resumes after a hold is cleared:

```bash
gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>
```

A dispatch of the workflow from master with the input `verify_drill` pushes the bundle
unsigned to the tag `verify-drill`, for the flux role's signature drill. It skips `promote`
and `tag`, so it never moves `prod`. The drill push carries the annotation
`io.homelab.verify-drill=true`, so its digest differs from the signed `sha-<commit>` digest of
the same commit. Without it, the drill tag pointed at a signed digest and verified. The
dispatch then runs `cosign verify` on the drill digest under `promote`'s identity, and the
run fails if the verification succeeds.

## Verification

Contract C2 *Verification* is the rule, and `scripts/deploy_tools/promote_lib/verify_promotion.py`
holds it. After `tag` moves `prod` to T, `verify` waits on the commit statuses that
notification-controller posts on T:

- **What it expects.** `flux/homelab`, plus `flux/<name>` for every name in T's changed set.
  `changed_set.changed_set` computes the set from T's `digests.json` and `prod`'s, as it does
  for `land.sh`'s wait. The set holds each name whose `footprint` moved, and every
  Kustomization whose `dependsOn` chain reaches one, such as a tag's `-deferred`. It also holds
  each per-tag kind a moved tag depends on, such as its `-prepull` or `-precheck`: those sit
  above the tag in the chain, so only the tag's footprint brings them in. A suspended
  Kustomization is left out: one whose document sets `spec.suspend: true`, and every
  Kustomization of a tag that T's `digests.json` marks `suspended`. A change under `_unclassified`, or a bundle with no
  `digests.json`, expects every name, and an empty set expects `flux/homelab` alone. The set
  also holds `soak` whenever it holds a tag, because `soak` has no `dependsOn` chain to join
  through (C2).
- **The soak gates.** `verify` expects `flux/soak` like any other name in the set, so a
  revision whose soak never posts times out and holds, and a `flux/soak` `failure` holds. D5.3b2
  had left `soak` out of the set until two live soaks had passed; D5.3b3 removed that
  carve-out on 2026-10-17. `land-wait` never waits on `soak` Ready. It reads the `flux/soak`
  status on R instead (`docs/deploy/landing/landing.md`).
- **What it never expects.** A Kustomization outside the set, so a failure that T did not
  cause never holds; the Flux alerts page it instead. A dependent whose status on `prod`'s
  commit already read `failure` is logged as `excused <name>` and not expected. `decide`
  records those statuses before `prod` moves, and `verify` reads that record rather than
  `prod`'s commit (H1.1i). A dependent is a member of the set only through its `dependsOn`
  chain, so a name whose footprint T changed is never excused.
- **Superseded.** Each poll reads `prod`'s digest before T's statuses, and once more before
  a `failed` verdict. When `prod` names another digest, a later run moved it past T, and
  `verify` prints `superseded` and exits 0. A failed read keeps the wait going and never reads
  as superseded. So does a read that finds `prod` absent, because no run deletes `prod`.
  GHCR has answered such a 404 for a `prod` that exists: on 2026-12-10 at 14:13:31 UTC, one
  HEAD in promote run 48562817505 answered 404 while `prod` named T's digest before and after,
  and no workflow run wrote a tag in between (#11871). The next poll is the retry, and the timeout
  bounds it. `verify` logs such a 404 with the response's `x-github-request-id` and `Date`, and
  so does every workflow step that reads a tag through `live_tag`, so a report to GitHub can
  name the request. A run is superseded only while `promote.SUPERSEDE` is on
  (*A superseding promotion skips the wait*, below).
- **T, not the trigger.** `decide` may pick a commit newer than the one whose CI started the
  run, and Flux posts statuses only on the commit `prod` names. `verify` reads T's own bundle,
  which `decide` pulled, never the `out/` this run rendered.
- **Only this promotion's statuses count.** `tag` stamps the time just before it moves
  `prod`, and `verify` ignores any status on T updated more than a minute before that. A
  commit promoted a second time, after a hold on it was cleared, still carries the first
  promotion's statuses, and an old `failure` would otherwise hold it again at the first read.
- **The verdict.** Every expected status `success` is `good`. Any `failure` or `error` is
  `failed`. A missing or `pending` status keeps the wait going and never reads as success, so
  the timeout ends it as `failed`, naming each name that had no `success`. *The timeout
  follows the chain* below derives it.
- **A Longhorn hop's failures are provisional** (#5997). The longhorn-manager pods serve
  the admission webhook that every PersistentVolumeClaim's dry run calls. Since #6009 the
  manager DaemonSet rolls one pod at a time, so the rule covers a residual window rather
  than a routine one: a webhook call can still fail while the one serving pod is busy, or
  on a node loss. A Kustomization holding a claim that reconciles in that window posts
  `failure`, then recovers on its next retry. So while `longhorn` is in
  the set, a `failure` or `error` on any other name is provisional, not only on a claim
  holder, because `crowdsec`'s failed claim also holds `traefik` and the routed tags behind
  it. A provisional failure ends the wait in one of two ways:
  - once `flux/longhorn` has read `success` for two of the bundle's largest
    `retryInterval`, 4 minutes;
  - while `flux/longhorn` has not read `success`, once `longhorn`'s own `timeout` plus
    those 4 minutes have passed since `verify` first read the failure, 14 minutes. So a
    `longhorn` that hangs or never posts holds then, not at `verify`'s timeout.
  - A `flux/longhorn` failure stays final. The cost is that a real failure during a
    Longhorn hop holds up to 14 minutes later than it would otherwise.
    `scripts/deploy_tools/promote_lib/storage_rollout.py` holds the rule.
  - Notification-controller's status description carries only the event reason, such as
    `reconciliation failed`. So `verify` cannot match on the message the webhook returned.
  - A `dependsOn` edge from every claim-holding tag to `longhorn` was the other remedy. It
    pulls 95 dependents into a Longhorn hop's set through `crowdsec` and `traefik`. A
    `longhorn` that stays not-Ready through a node outage would also hold every one of them
    at `DependencyNotReady`, so it was rejected.
- **A `kustomize-controller` rollout's failures are provisional** (#6013). A hop that changes
  `kustomize-controller`'s own Deployment replaces the pod that is reconciling. The old pod
  posts `failure` for `flux` and for `soak` as it goes, and the new pod posts `success` for
  `flux` about 12 seconds later and waits on the same soak Job again. So while `flux` is in
  the set, a `failure` or `error` on `flux` or `soak` is provisional, and a later `success`
  reads good. With none, each turns final at its own bound:
  - `flux` 15 minutes after the poll that first read the failure, so a real `flux` failure
    does not hold at `verify`'s timeout, which can run to hours.
  - `soak` at `verify`'s timeout, because its `success` comes only when the soak Job
    completes. The cost is that a real soak failure in a Flux hop resets `prod` only then.
  - A failure on any other name stays final.
    `scripts/deploy_tools/promote_lib/controller_rollout.py` holds the rule.

`settle` applies the verdict:

- **`good`** tags `sha-<T>` as `last-good`.
- **Anything else** writes `<T> failed=<names>` to `DEPLOY_HOLD`, then resets `prod` to the
  digest `decide` read for `last-good`, then writes that digest to `PROD_DIGEST`. The hold
  comes first, the order `deploy_handlers.py:_rollback_k8s` uses for `hold_sha`, so a reset
  that fails still stops the next promotion. A hold write that fails still attempts the
  reset, and the step names both results. A `verify` that ended with no verdict, because it
  crashed, timed out as a job or was cancelled, holds as `<T> unverified`.
- **Anything else, when T changes a forward-only tag**, writes T's SHA alone to
  `DEPLOY_HOLD`, tags `sha-<T>` as `held` and leaves `prod` on T (*Forward-only tags*).
- **Anything else, when T changes a snapshot role**, writes `<T> stateful=<names>` to
  `DEPLOY_HOLD`, tags `sha-<T>` as `held`, leaves `prod` on T, and the `post` job posts the
  hold (*Snapshot roles hold without a reset*). This branch comes before the forward-only one.

**Every move of `prod` writes `PROD_DIGEST`**: `tag` on a promotion, and `settle` on a reset.
A failed write fails the job after the move. Slice D2.6d's deploy-pipeline exporter compares
the variable with `prod`'s live digest and pages on a mismatch.

**Both `prod` and `last-good` exist, or neither does.** A registry with neither tag is the
first run, which promotes the newest eligible commit. Only a `good` verdict writes
`last-good`. `decide` therefore never takes `prod`'s digest for a verified one: that version
may still be in verification, and a later failure would reset to it.

A first run on an empty registry has two costs:

- From its move of `prod` until its `settle` tags `last-good`, every other `decide` reads
  `prod` alone and ends as `error`. Each commit such a run would have promoted waits for the
  next run.
- A first run that fails its verification has no `last-good` to reset to, so `settle` writes
  the hold and leaves `prod` where it is. Once the hold is cleared, every `decide` ends as
  `error`. After a second read confirms that the tag is absent, the operator tags the
  digest they accept as good (**operator-only**):

  ```bash
  flux tag artifact oci://ghcr.io/danielh2018/homelab-manifests@<digest> --tag last-good
  ```

**A verification in flight blocks the next one.** Two checks enforce it:

- `prod` and `last-good` name the same digest except between a run's `tag` and its `settle`,
  or after a hold without a reset. While they differ and `prod` is not the `held` digest,
  `decide` waits, re-reading `DEPLOY_HOLD` each 30 seconds, and gives up as `current` after
  350 minutes (*The cap*). A read of `DEPLOY_HOLD` or of a tag's digest, `superseding`
  included, that answers with a 5xx is tried again 10 seconds later, three reads in all,
  before it ends the run as `error` (#6269, #6499). One of `prod` and `last-good` that
  reads absent beside the other is read again up to three more times, 10 seconds apart,
  because GHCR has answered 404 for a tag that exists. A tag still absent after those reads
  ends the run as `error`, with the 404's `x-github-request-id` and `Date`. Any other read
  failure ends the wait at once. After the wait, `decide` reads the commits the tags name,
  and there a 404 on either ends the run at once. The commit such a run would have promoted
  waits for the next merge, a manual dispatch or the weekly schedule, and `PromotionStalled`
  pages after two hours.
- `tag` moves `prod` only while it still names the digest `decide` read. Two runs can decide on
  the same `prod` when the second run's `promote` job runs while the first run's `tag` waits
  on the group. The first `tag` moves `prod`, and the second finds it moved, logs a warning,
  and moves and verifies nothing. The first run's `settle` then dispatches one more run, so
  the second run's commit does not wait for the next merge (*Publishing and promotion*).

**A serial commit deploys alone.** A serial commit changes the role of a forward-only pin,
the `flux` role, a secret's file or the service list
(`scripts/deploy_tools/promote_lib/serial.py:is_serial`). Its failure is hard to undo or reaches
every service, so its verdict covers no other change:

- `decide` promotes the commits that merged before it, then the serial commit, then the ones that
  merged after. Each is a promotion of its own, and `settle` dispatches the next.
- A commit before it that changes no deploy tag costs no promotion of its own.
- When a commit before it still has CI running or no bundle, `decide` waits up to 10 minutes for
  it (`serial.py:ISOLATE_WAIT_S`). After that, or when that commit's CI is red, the serial commit
  deploys with it, and `decide` prints which commits it carries.
- A serial commit shares no verification through a superseding promotion either, unless the
  other commit changes no deploy tag.

**A superseding promotion skips the wait** (D7.5). With `promote.SUPERSEDE` on, a
`decide` that finds a verification in flight may promote T over it instead of waiting, under
the conditions `scripts/deploy_tools/promote_lib/supersede.py` states. T's verification then
expects the names T changes against `last-good`, which covers the superseded commit's
changes too, and `tag` tags T `superseding` so it is not superseded in turn. `decide` prints
`<T> supersedes the verification of <P>`. Any failed condition prints why and waits as before.
The operator turned `SUPERSEDE` on in D7.6. Setting it back to `False` restores the wait for
every run.

One window stays open by decision. `settle` reads `prod` and then writes, so a P that fails as
T's `tag` moves `prod` can still reset it. T's `verify` then prints `superseded`, and the cluster
ends on `last-good` with P's hold set, as it would without T.

**A verdict counts only while `prod` names its target** (D7.1). `settle` reads `prod`'s
digest before it writes anything, and again before its reset. When a later run has moved
`prod` past T, `settle` writes neither `last-good`, the hold, `held` nor the reset, and
dispatches nothing. A failed read applies the verdict as before, and so does a read that finds
`prod` absent. `tag` reads `DEPLOY_HOLD`
again just before it moves `prod`, and moves nothing unless it still reads the value `decide`
read: `none`, or the `failed=` hold the revert rule passed. A superseding `tag` also moves
nothing once `last-good` has moved since `decide` read it (D7.7). A run is superseded only
while `SUPERSEDE` is on, and both reads are inert while it is off. `scripts/deploy_tools/tests/promote/test_promote_settle_owner.py` runs both steps against fake
binaries.

`tag` also reads `prod` just before the move, and moves nothing unless `prod` still names the
digest `decide` read. When `decide` read a digest and `prod` reads absent, `tag` reads it up
to three more times, 10 seconds apart, because no run deletes `prod` and GHCR has answered 404
for a `prod` that exists. A `prod` still absent after those reads fails the job, and `tag`
moves nothing. `scripts/deploy_tools/tests/promote/test_promote_settle.py` runs the step.

`verify` and `settle` join no concurrency group: GitHub keeps one pending job per group and a
newer one cancels it, so a pending `settle` could be dropped with its hold unwritten. Without
the two checks, a second run could move `prod` past a T that `verify` still waits on, Flux
would never post T's statuses, and the timeout would write a false hold. A run that never
settles leaves `prod` and `last-good` apart, and every later run reports `current`. Slice
D2.6d's `PromotionStalled` alert pages that stall.

`decide` names one cause of that stall: a run that ended without its `settle` job, as when
GitHub never created the job (#7863). Once no other `promote` run whose `promote` job has
completed has been in progress for `LOST_SETTLE_S` (10 minutes), `decide` stops waiting and
ends `current`. A later run whose `promote` job waits behind this one on the concurrency group
does not count: it has moved nothing. Nor does a run GitHub still lists as in progress after
every one of its jobs completed: it can settle nothing. `decide` outputs `prod`'s commit and digest as
`lost_settle` and `lost_settle_digest`, and the same run's `reconcile` job acts on them
(#7865). `decide` never moves `last-good` itself, because its job holds no write to the
registry.

`reconcile` reads the `homelab/promote-verdict` commit status that the lost run's
`verdict-status` job posted on `prod`'s commit. `verdict-status` runs beside `settle`, not
before it, so a run that lost its `settle` still posts it. While `prod` still names the
digest, `reconcile` acts as follows:

- A `success` status described `good <digest>` moves `last-good` to the digest. Then
  `reconcile` dispatches a run for master's newest green commit when that commit is newer,
  as `settle` does (#7877). This run's `decide` ended `current`, so without the dispatch the
  commit that started it would wait for the next merge.
- A `failure` status for the digest writes the hold `settle` would have written, unless a
  hold already stands. The status's last word is that form. `stateful`, for a commit that
  changes a snapshot role, writes `<commit> stateful=unverified`. `no-reset`, for one that
  changes a forward-only tag, writes `<commit>` alone. Both tag the digest `held` and leave
  `prod`, because a reset would roll back migrated state. `reset` writes
  `<commit> unverified`, and the operator then dispatches `reset_to_last_good` and clears the
  hold once the reset lands.
- A missing status, or one for another digest, takes the form from `decide`, unless a hold
  already stands. On the lost-settle path, `decide` reads `prod`'s and `last-good`'s
  bundles, and its `hold_form` output names the form the snapshot roles and forward-only
  tags `prod` changes need. `stateful` writes `<commit> stateful=unverified`, and
  `no-reset` writes `<commit>` alone; both tag the digest `held`. `reset` writes
  `<commit> unverified` (#7876).

A failed read of `prod`, the hold or the statuses writes nothing and fails the job, and the
next run names the state again. A read that finds `prod` absent counts as a failed read. A failed read of either bundle ends `decide` as `error`, so
`reconcile` does not run and writes no hold that would invite a reset. `decide`'s reason keeps the two operator-only commands for
a `reconcile` that keeps failing.

**Clearing a hold** is the operator's decision: set `DEPLOY_HOLD` back to `none` (*Publishing
and promotion*), then dispatch `promote` with `-f sha=<master tip>`. An agent may run the clear
once the operator approves its permission prompt. `decide` promotes the newest
eligible commit.

**A clear alone re-holds while a failed Job stands under an unchanged name.** Flux does not
re-run a failed `<tag>-verify` Job, and the next promotion applies the same Job name, so the
same failure holds again. When a verify Job failed for an environmental reason, delete the
Job before the clear (**operator-only**). `docs/recovery/drills/volume-snapshot-drills.md`, *A verify Job
that failed for an environmental reason*, has the steps.

**A clear also re-holds while daniel-pi5 is broken but still reads Ready.** The `homepage`
Deployment prefers that node for its second copy, so a pod that cannot start there fails the
rollout. When the failed name is `homepage` and its stuck pod is on daniel-pi5, first run
`sudo k3s kubectl cordon daniel-pi5` on daniel-box (**operator-only**). After the repair, run
`sudo k3s kubectl uncordon daniel-pi5`, or the node stays unused.

**The revert rule is off.** `promote.REVERT_RULE` is `False`. Turning it on is an
**operator-only** ruling, made in a PR of its own. With it on, a
`failed=` hold would let `decide` promote a descendant of the held commit whose `footprint`
for every failed name equals `last-good`'s, and `settle` would set `DEPLOY_HOLD` to `none` once
it verifies. A hold in any other form, and a `failed=` hold that names `soak`, never qualify.
A failed per-tag kind such as `<tag>-verify` is judged by `<tag>`'s footprint, which counts its
files. A failed name that neither `digests.json` keys never matches, and no name matches while
`_unclassified` differs (`promote_lib/verify_promotion.py:footprints_match`). One race is accepted
with it on: a `reset_to_last_good` that overlaps a revert candidate's `tag` can leave the hold
naming the candidate instead of the commit that failed. `prod` still ends on `last-good` with a
hold set.

**`probe.py landing` shows the hold:**

```text
DEPLOY_HOLD (promote workflow, Flux-owned tags): none
prod: 3cf44936 sha256:4e55da43005e   last-good: the same digest as prod
```

It reads `DEPLOY_HOLD` with one `gh variable get`, `prod` from the `OCIRepository`
`homelab`'s `status.artifact` with the read-only `kubectl`, and `last-good` with one GHCR
manifest fetch. Each read has a 5-second timeout. A read that fails prints `unknown` on its own
line, and `prod` is reported equal to `last-good` only when both digests were read.

### Forward-only tags

Longhorn supports no downgrade, and MetalLB's CRDs carry a conversion webhook, so a reset of
`prod` after a failed bump would re-apply the older version over upgraded objects. A k8s role
whose `defaults/main.yml` sets `flux_forward_only: true` is a forward-only tag. Three rules in
`scripts/deploy_tools/promote_lib/forward_only.py` follow from it.

- **A hold without a reset.** `decide` names, in its `no_reset` output, each forward-only tag
  whose `footprint` differs between T's `digests.json` and `last-good`'s, or that one of
  the two lacks, and a name there makes its `hold_form` output `no-reset` unless T is
  stateful. On anything but `good`, `settle` then writes T's SHA alone to `DEPLOY_HOLD`,
  never the `failed=` form, so the revert rule never clears it. It leaves `prod` on T and
  tags `sha-<T>` as `held`. `decide` reads `held` once the hold is cleared: a `prod` that
  names the `held` digest is settled, so the in-flight wait does not stall the next run.
- **The gate.** Every commit in (`last-good`, T] that changes `k3s_longhorn_version` or
  `k3s_metallb_version` must map to the merged PR whose merge commit it is, and that PR's
  head must carry a successful `homelab/upgrade-gates` status. `land.sh` posts the status at
  the merge, and `land.sh --regate <pr>` re-posts it. For a commit the move newly applies,
  in (`prod`, T], the status must be at most six hours old.
- **The backstop.** (`prod`, T] may change each pin in one commit only, and
  `k3s_longhorn_version` may move one minor release at most between `prod` and T. It catches
  a merge that bypassed `land.sh`.

A commit that fails the gate or the backstop makes `decide` write T's SHA to `DEPLOY_HOLD`
and print `held`, so nothing moves. A failed PR lookup or status read prints `error`. The way
out is **operator-only**: fix forward through a PR, run `land.sh --regate <pr>` for each bump
the hold names, then clear the hold. For a failed Longhorn bump, the recovery is
`docs/recovery/longhorn-disaster-recovery.md`, never a revert.

### Plumbing tags are never pruned

A role whose loss is an outage sets `flux_prune: false` in its defaults, so a render that drops an
object, or the whole tag, leaves it serving. An object removed from such a tag therefore stays
live: a dropped RecurringJob keeps running with its own `retain`. The PR that removes one names it
and carries its **operator-only** delete. The publish fails when a member that
`scripts/deploy_tools/bundle_census.py:NAMED_MEMBERS` lists drops. Nothing reports any other
dropped object, except that `scripts/dev/vendor_manifest.py` prints each object that a refreshed
vendored file lacks.

### Snapshot roles hold without a reset

`promote` runs in CI and cannot reach Longhorn. A reset of `prod` after a failed revision would
apply the old image onto data the failed image may have migrated, the state `volume-snapshot`
exists to prevent. So a failed revision that changes a snapshot role holds without a reset.
`scripts/deploy_tools/promote_lib/stateful.py` holds the rules.

- **Which revisions.** `decide` names, in its `stateful` output, each snapshot role whose
  `own` digest differs between T's `digests.json` and `last-good`'s, or that one of the two
  lacks. A snapshot role is a tag whose `cluster/<tag>-snapshot/job.yaml` T's bundle holds
  (*The snapshot Job*). `own` is the digest that renames the snapshot Job, so a role whose
  `own` is unchanged took no snapshot for T and does not count.
- **The trigger is a changed snapshot role, not a failed one.** A revision that changes sonarr
  and breaks traefik holds without a reset too, and traefik stays broken until the operator
  acts. A reset would roll sonarr, which applied T, back onto data T may have migrated.
- **The hold.** On anything but `good`, `settle` writes `<T> stateful=<names>`, where
  `<names>` are the names `verify` printed as failed or timed out, or `unverified` when it
  printed none. The value never takes the `failed=` form, so the revert rule never clears it.
  `settle` tags `sha-<T>` as `held` and leaves `prod` on T. When T also changes a
  forward-only tag, the stateful form wins
  (`scripts/deploy_tools/promote_lib/decision.py:Decision.hold_form`);
  neither resets.
- **The post.** Once the hold is written, the `post` job runs `promote.py hold`, which posts
  to the `discord_alert_webhook` channel through the `DEPLOY_DISCORD_WEBHOOK` repository secret,
  a copy of `discord_alert_webhook`. It names the held SHA, every changed tag and
  every failed name, each marked as a snapshot role or not, and, when `soak` failed, the soak
  Job and the command that reads the services it named. Then, for each changed snapshot
  role, it prints the `digest8`, each claim's snapshot prefix, and a command block in the
  revert runbook's Branch 1 order: classify, two suspends, the `volume_revert.py` run, two
  resumes. Beside the classify command it prints `prod@sha256:<digest of sha-<T>>`, the
  string a role that attempted T reads in `.status.lastAttemptedRevision`. CI cannot read the
  cluster, so every changed snapshot role gets a block, and the classify step picks which to
  revert. A message never passes Discord's 2,000 characters: a header that lists every tag
  splits across messages, and no line or block is cut. Each block runs the revert once per
  claim namespace, passing `--namespace`, and the header says so when the checkout lacks
  `scripts/backup/volume_revert.py`. A 429
  gets one retry after its `retry_after`, up to 10 seconds. A failed post fails the run red;
  the hold is already written by then.
- **The way out** is **operator-only**: the runbook in `docs/recovery/drills/volume-snapshot-drills.md`, then
  a clear of `DEPLOY_HOLD`. A hold whose verify Job failed for an environmental reason takes
  that runbook's *A verify Job that failed for an environmental reason*.

### The reset input

A `promote` dispatch with `reset_to_last_good` set moves `prod` to `last-good` and does nothing
else. It runs only from master's copy of the workflow, and dispatching it is **operator-only**.
It skips render, publish and promotion, and refuses a dispatch that also sets `sha` or
`verify_drill`. `scripts/deploy_tools/promote_lib/reset.py` holds the rules.

**Only two accounts can start a `promote` dispatch or re-run.** They are the operator's
account and the workflow's own `GITHUB_TOKEN`, which `settle` dispatches with. Every job's
`if` reads `github.triggering_actor`, so a dispatch or re-run by any other account, such as
DanielClaudeBot, skips every job. The `refuse-starter` job then fails the run, so the refusal
shows red. A re-run is gated too, because a re-run keeps the original run's inputs and
`github.actor`. A dispatch with the bot's token on 2026-11-13, run 43504535147, ran only
`refuse-starter`, which failed it.

- **Its concurrency group is `promote-reset`, not `promote`.** In `promote`, the reset would
  wait behind a `decide` that waits on a verification in flight, for up to 6 hours, and a
  run that the next merge starts would evict it while it was pending.
- **It decides, then writes.** The `reset-check` job reads with read-only tokens. The
  `reset-move` job checks out nothing and holds `packages: write`. It moves `prod` only while
  `prod` still names the digest `reset-check` read, and then records PROD_DIGEST. A live
  `prod` already on `last-good` succeeds and moves nothing. Any other digest moves nothing
  and fails, naming both.
- **It refuses without a hold.** `DEPLOY_HOLD` reading `none`, an empty value, a missing
  variable and a failed read all refuse. Without a hold, the next promote run would move
  `prod` forward again. To set a hold, run `gh variable set DEPLOY_HOLD --body <reason> -R
  DanielH2018/server` (**operator-only**).
- **It refuses while a verification is in flight.** When `prod` and `last-good` name the same
  digest, the reset moves nothing and succeeds. When they differ, it proceeds only if
  `DEPLOY_HOLD`'s first word is a commit X and the digest of `sha-<X>` equals `prod`'s. That
  hold means the run that moved `prod` has settled. Any other difference means a run is
  between its `tag` and its `settle`. The refusal names `prod`'s commit and the in-progress
  `promote` runs. To proceed, wait for that run's `settle`, or cancel it with `gh run cancel
  <run-id> -R DanielH2018/server` (**operator-only**), then dispatch again.
- **It ignores the reboot window below.** It moves `prod` back to a revision the cluster
  already ran.

### No promotion runs into the weekly reboot

The reboot kills the soak Job's pod, recreates pods and fires critical rules after the move.
M2's `weekly-reboot` mute is an Alertmanager route, so it silences nothing `verify` reads. A
promotion verifying across the reboot would therefore hold.
`scripts/deploy_tools/promote_lib/reboot_window.py` holds the rules.

- **The window.** It opens T's own derived verify timeout before the reboot, and it closes when
  M2's mute ends. The reboot is the cron's fire plus `weekly_reboot_shutdown_delay_minutes`,
  and the mute ends `weekly_reboot_mute_recovery_minutes` after the reboot. `decide` reads the
  `weekly_reboot_*` variables from `estate/vars.yml` in its checkout.
  At the committed schedule, the window closes at 08:15 UTC on Sunday and opens between about
  02:05 and 07:30, depending on T.
- **Which timeout `decide` reads.** It is T's own, from `verify_promotion.expected_set`, the
  function `verify` calls, so the two cannot disagree.
- **`deferred`.** Inside the window, `decide` ends the run with the verdict `deferred` and
  moves nothing. It never waits in its job, because a wait before `verify` would come out of
  `verify`'s budget and time out into a false hold.
- **The scheduled run.** `promote.yml`'s `schedule:` cron fires at the window's end and
  promotes master's tip. It skips render, images and publish, because every commit merged
  in the window was published by its own run. GitHub reads the cron as a literal, so
  `scripts/deploy_tools/tests/promote/test_promote_reboot_window.py` derives it from the same
  variables and fails when the two differ. GitHub can start a scheduled run late or skip it,
  and it started every Sunday run from 2026-10-25 to 2026-11-29 between 4h56m and 8h40m late.
- **The window-end dispatch.** So the window's commits do not wait for that run,
  daniel-box's `homelab-promote-window-end.timer` (`hosts/components/promote-window-end/`)
  fires at the same minute and dispatches `promote.yml` with `sha` set to master's newest
  green commit, as `sys_user`, whose gh login `refuse-starter` accepts. Its minute renders
  from the same `estate/vars.yml` keys, and
  `hosts/lib/tests/components/test_promote_window_end_component.py::test_the_timer_fires_at_the_minute_promote_yml_s_cron_names`
  fails when the two differ. The scheduled run stays as the fallback and finds `prod`
  current when the dispatch worked.
- **`land-wait`.** Each poll inside the window moves the give-up deadline to the window's end
  plus the base timeout, and prints when the window ends. `land-wait` holds no T's bundle,
  so it reads the widest window any T has, `promotion_window.VERIFY_CAP_S`. A `land.sh`
  deadline still caps the wait.

### The timeout follows the chain

`scripts/deploy_tools/chained_timeout.py:promote_timeout` derives `verify`'s wait from T's bundle and its changed set, the same set
`verify` expects, so the two cannot disagree. With `dependsOn` edges, a Kustomization starts
only after its dependencies finish, so the wait sums five terms:

- **The longest path.** The longest `dependsOn` path in T's bundle that ends at a changed
  name. A changed name on the path counts its own `timeout`. An unchanged ancestor counts no
  `timeout`: Flux still waits for it to reconcile T, but its apply changes nothing, and a
  healthy one passes its health check at once. Each edge on the path counts one
  `--requeue-dependency` interval, 10 seconds. A Kustomization whose dependency is
  not Ready requeues after that interval and no sooner. The walk covers every Kustomization in
  the bundle, so `cluster-vars` counts whenever it sits on the path.
- **The queueing term.** The smaller of two bounds on when the last changed name, dependents
  included, finishes. The first is the number of changed names divided by `--concurrent` and
  rounded up, times the largest `timeout` among them. The second is Graham's bound for
  greedy list scheduling: the other names' `timeout`s summed, divided by `--concurrent` and
  rounded up, plus the largest. The first is the smaller for equal `timeout`s. The second is
  the smaller when one long `timeout` sits among short ones, which the first would charge in
  every round (#5482). `scripts/deploy_tools/chained_timeout.py:queueing_s` has the proof, and
  `scripts/deploy_tools/tests/promote/test_chained_timeout.py::test_greedy_scheduling_never_finishes_past_the_queueing_bound`
  simulates it. A Kustomization that
  waits on health holds one of the Kustomize controller's workers, so a revision that changes more
  names than `--concurrent` queues behind the workers. The flux role sets `--concurrent` to
  `k8s_rollout_batch_width`, 5, the width the deploy play rolls workloads at, plus one worker
  for the soak. Without the term `verify` would time out on such a revision and write a false
  hold.
- **What the soak needs once the changed names are Ready.** `soak` has no edges and holds its
  own worker from the start of the rollout, so it is in neither term above. The render sizes its
  `timeout` for every Kustomization in the bundle, so `verify` takes that wait off and keeps the
  rest: the fleet's longest soak wait and two minutes, 18.5 minutes in all with a 15-minute rule
  (`chained_timeout.py:_judging_s`). `verify` may therefore give up on a stuck change while the
  Job still waits. The Job ends within a poll once `homelab` moves off R, which a reset or the
  next promotion does. When `prod` and `last-good` differ, as after a hold with no reset, the
  soak judges what T changes against `last-good`. The first two terms then count those names
  too, and the expected statuses do not change.
- **The `OCIRepository` interval**, 15 seconds.
- **The largest `retryInterval`**, 2 minutes on every Kustomization the renderer writes.

The root `homelab`'s 5-minute `timeout` is the floor of the first two terms.
`scripts/deploy_tools/tests/promote/test_chained_timeout.py` holds
`chained_timeout.REQUEUE_DEPENDENCY_S` equal to the `--requeue-dependency` the flux role
renders. `tests/k8s/workloads/test_flux_role.py` holds `chained_timeout.CONCURRENT` equal to
the `--concurrent` the role renders, less the soak's worker.
A `dependsOn` naming a Kustomization the bundle does not hold, or a cycle, fails `verify`
with no verdict, and `settle` holds it as `<T> unverified`.

**The cap.** The derived timeout is capped at 5.5 hours, `promotion_window.VERIFY_CAP_S`. A
`verify` job that its own `timeout-minutes` stops leaves no verdict, and `settle` writes
`<T> unverified`, which names no Kustomization. At the cap `verify` prints `failed` with the
names that never passed, and `settle` writes that hold like any other timeout. Three limits
are sized from the cap, and the `promote-verify-*` and `promote-job-timeout-*` rows of
`tests/repo/census_rows/test_census_rows_workflows.py` hold them against each other:

| Limit | Value | Why |
|---|---|---|
| `verify`'s `timeout-minutes` | 335 | above the 330-minute cap plus one poll |
| `decide`'s in-flight wait, `IN_FLIGHT_WAIT_S` | 350 minutes | `verify`'s 335 and `settle`'s 5, plus 10 for runner queueing |
| the `promote` job's `timeout-minutes` | 360 | above the wait, and GitHub's limit for a hosted job |

A wait shorter than a verification is safe and costs a promotion. `decide` gives up as
`current` and moves nothing, and the commit waits for the next run.

**The size.** At the defaults, each Kustomization's `timeout` is
`scripts/lib/k8s_roles.py:ROLLOUT_TIMEOUT_DEFAULT`, 10 minutes:

- a change to bento-pdf alone expects bento-pdf: one timeout and one queueing round, 22.3
  minutes with the interval and the retry;
- a change to a tag and its `-deferred` dependent: two timeouts, one hop and one round, 32.4
  minutes;
- a rotation that changes `cluster-vars` and the one tag that substitutes from it: the same
  32.4 minutes for the tags;
- the soak, which every set holding a tag also holds, adds its longest wait and two minutes. For
  a bundle holding that rotation's two Kustomizations alone, with a longest soak wait of 210
  seconds, the wait is 37.9 minutes. `land-wait` restates that figure as
  `wait.py:PROMOTE_TIMEOUT_S` and gives up at twice it;
- in the bundle published on 2026-12-26, a change to one tag and its dependents waits 1.0 to 1.8
  hours for 60 of the 77 tags, 2.0 for sonarr, 2.9 for valheim, 3.1 for jellyfin and up to 4.2 for
  the rest below the cap. `home-assistant`, `authelia`, `crowdsec`, `traefik`, `traefik-crds`,
  `homelab-namespace` and `cluster-vars` reach the cap;
- `land-wait` holds no bundle to size a wait from, so each poll it reads the listed `soak`
  Kustomization's `timeout`, which no `verify` outlasts by more than the interval and the
  retry, and gives up no sooner than twice that sum (`wait.py:soak_deadline_s`). A hold
  that `settle` writes ends it sooner. A lander unit's `LAND_DEADLINE` caps the wait below that,
  and `docs/deploy/landing/landing.md` says how the units size it (#5427). While a verification
  of an earlier commit is in flight, M's `decide` waits on it, so `land-wait` counts its timeout
  again from each poll that reads one, for up to `IN_FLIGHT_WAIT_S`;
- a revision that changes every caller of `workload.pod_shell` queues in rounds of up
  to each role's `timeout`, so it can reach the cap. The soak's own chain already does: on
  2026-10-23 the published bundle's 115 Kustomizations, all counted as changed, chain to
  33006s against the cap's 19800s. Longhorn v1.13.0 raised the `longhorn` timeout from 2m to
  10m, which moved the chain from 31920s (#5972), D5 step 29's `flux` and
  `flux-deferred` moved it from 32016s, and D5 step 30's `homelab-namespace`, which every
  tag rendering into `homelab` depends on, moved it from 32256s. H2.3b's `longhorn-restore-drill`,
  which waits on `homelab-namespace` and `longhorn`, moved it from 33006s to 33126s. The soak's wait is therefore clamped at the
  cap, as `verify`'s is, and the `# DECIDED:` at `promotion_window.py:VERIFY_CAP_S` records
  why the clamp stands (#5868).

## The bundle

The bundle publishes the deploy tags of every entry in `k8s/services.yml`. `promote.py published-tags`
prints them. A tag whose entry goes is left out, and the tag rule refuses that change while its role stays (*A Flux-owned service stays
Flux-owned*). The publish floor fails `published-tags` and `check-bundle` when the list
publishes no `coredns`, `longhorn`, `metallb` or `traefik`, so an empty or shrunken list
publishes nothing (`scripts/deploy_tools/bundle_census.py:PUBLISH_FLOOR`).

The build step passes each published tag to the renderer with `--role` and no
`--secret-stubs`. No `--secret-stubs` is what selects placeholder mode, the only mode that
publishes (`docs/deploy/homelab-render.md`, *Placeholder mode*). With no published tag the step runs
`homelab_render.py cluster` with `--shared-only --all-images` instead, because `cluster`
without `--role` renders every tag. That bundle holds the shared kinds and a root listing them,
and no tag. Both branches pass `--all-images`, so the bundle's `images/digests.json` records every built image.

The bundle's own steps are the composite action `.github/actions/render-bundle`. It renders the
bundle with each ref pinned at its digest (`--image-digests`), checks it, scans it and uploads
it. One of two jobs runs it, depending on whether the commit needs an image built:

1. `contexts` renders the image contexts, and `promote.py known-digests` reads the image digests
   out of the newest published bundle that cosign verifies. When that bundle records every
   image and GHCR serves each digest (`scripts/deploy_tools/ci_images.py:reuse`), `contexts`
   runs the action itself. `images` and `render` are then skipped, and `publish` follows.
1. Otherwise `images` reuses each digest the bundle records, and builds and pushes every other
   image.
1. `render` then runs the action with the digests `images` settled.

`contexts` and `render` both hold read permissions only, so the shorter path gives rendering
code no token it lacked. The `promote-publishes-the-bundle-one-job-checked` row of
`tests/repo/census_rows/test_census_rows_workflows.py` holds the conditions that choose the path.

The `promote-render-no-tag-branch-renders-the-shared-kinds` row of
`tests/repo/census_rows/test_census_rows_workflows.py` fails a no-tag branch without
`--shared-only` or `--all-images`.

After the census, the step `ciphertext` runs `secret.py check <file>…` on
every `*.sops.*` file under `out/cluster/`, and fails when it finds none. `.gitleaks.toml`
skips those copies, so this check stands in for the scan there. The same test fails the
workflow when the step is missing or runs after gitleaks.

The bundle holds:

- `cluster/<tag>/`, each published tag's manifests and their `kustomization.yaml`, with a
  byte copy of each secret file its role ships whole (*Secrets that ship whole* below).
- `flux/<tag>.yaml`, the Kustomization `<tag>` in `flux-system`. It applies
  `./cluster/<tag>` from the `OCIRepository` `homelab` with `prune: true`, `wait: true`, the
  default deletion policy and `scripts/lib/k8s_roles.py:ROLLOUT_TIMEOUT_DEFAULT`.
  The default policy follows `prune`, so deleting the Kustomization deletes the objects it
  applied. A tag's `-snapshot` and `-prepull` take the default policy too. `flux` and every
  other Kustomization in the bundle set `deletionPolicy: Orphan`
  (`docs/archive/contracts.md`, *Deletion policy*). Deleting `flux` under the default policy would
  delete the Flux CRDs, and every Kustomization with them. Deleting `flux-deferred` would cut Flux
  off from its source. `Orphan` is also what lets a role stop deferring a file: `<tag>` adopts the
  objects `<tag>-deferred` applied, where a finalizer would race that and delete them first.
  A role changes two of those fields. `flux_prune: false` in its `defaults/main.yml` renders
  `prune: false`, and `ROLLOUT_TIMEOUT` in its `builder.py` replaces the default `timeout`.
  Each must be a literal, and `scripts/lib/k8s_roles.py:role_defaults` refuses anything else.
  It substitutes exactly when the render of its own directory, `cluster/<tag>/`, holds a
  placeholder, as *Which Kustomizations substitute* below says.
- `flux/cluster-vars.yaml` and `cluster/cluster-vars/`, the `cluster-vars` shared kind,
  described below.
- `flux/kustomization.yaml`, which lists every other file in `flux/`. The root Kustomization
  `homelab` applies it.
- `digests.json`, described below.

A published tag that defers files also gets the Kustomization `<tag>-deferred`, the second
document of `flux/<tag>.yaml`. It applies `./cluster/<tag>-deferred` with the tag's `timeout`
and depends on `<tag>`. It always renders `prune: true`, because `flux_prune: false` reaches
`<tag>` alone (operator ruling, 2026-10-22, D5 step 29). A deferred object that must never
be pruned therefore belongs in the role's own directory. The publish census admits that second document only for a tag that
defers files (*The publish census*, the per-file rule).

D5's per-tag kinds, `<tag>-snapshot`, `<tag>-prepull` and `<tag>-verify`, follow in the same
file in that order, each applying its own `./cluster/<tag><suffix>`. `<tag>-snapshot` inherits
`<tag>`'s edges, and `<tag>` then depends on `<tag>-snapshot`, so the role applies only after its
snapshot is taken. `<tag>-prepull` does the same beside it, never after it (*The pre-pull Job*
below). `<tag>-verify` depends on the tag's last Kustomization: `<tag>-deferred` when the
tag has one, `<tag>` otherwise. It also depends on the last Kustomization of each tag the role
names in `flux_verify_after`, so its Jobs probe that tag's rolled pod; `crowdsec` names `traefik`
(`RoleDefaults.verify_after`, #5999). A `K8S_APPLIES_LAST` tag waits on no other tag's
`-snapshot` or `-verify`. A published tag whose role declares `k8s_autodeploy_snapshot_pvcs`
renders `<tag>-snapshot` (*The snapshot Job* below). A published tag whose builder defines
`verify(ctx)` renders `<tag>-verify`; sonarr and radarr were the first, in D5.20.
`<tag>-verify` keeps the bundle's default `timeout` unless a
Job in it sets an `activeDeadlineSeconds` within 60 seconds of it, and then takes that deadline
plus 60 seconds, so a hung Job fails on its own deadline (`ordering.verify_timeout`).

### Which Kustomizations substitute

The renderer decides substitution per Kustomization directory, not per tag. A directory
substitutes when its placeholder key set is not empty: the secret keys whose R2 sentinel
survives the first placeholder pass in that directory's render. `placeholders.py` computes the
set in process, and every consumer reads that one set (contract C1, *Substitution and
escaping*).

- **A substituting directory's Kustomization gets two fields.**
  `postBuild.substituteFrom` names the Secret `homelab-cluster-vars`, and `dependsOn` names
  `cluster-vars`. The edge makes Flux wait until `cluster-vars` is Ready,
  so the Secret exists before the build substitutes from it. The renderer also writes a
  literal `$` there as `$$` when `$`, `{` or a secret reference follows it, and
  substitution turns it back into `$`.
- **Any other directory gets neither field.** Flux never substitutes it, so a literal `${`
  reaches the cluster as written, with no escape. A route alone does not make a directory substitute,
  because `domain` is published and renders as a literal.
- **`cluster-vars` never substitutes.** Its directory holds no rendered template.
- **`<tag>` and `<tag>-deferred` decide separately.** A placeholder in `cluster/<tag>/`
  alone gives `<tag>` both fields and `<tag>-deferred` neither, and the reverse split the
  reverse. The footprint rule still counts per tag, so a cluster-file edit moves the
  footprint of a tag whose either directory substitutes.
- **The projection is `spec.postBuild`.** A reader that sees only the written bundle reads
  that field: the publish gate *source* below, and `promote.py verify`'s timeout.

`scripts/renderer/tests/bundle/test_renderer_bundle.py` holds the predicate: a fixture with a
placeholder gets both fields, one without gets neither and keeps `${HOME}` as written.

### Ordering: `dependsOn`

The renderer generates every `dependsOn` from its own dependency map, and no template
writes one. The `no-template-hand-writes-depends-on` row of
`tests/repo/census_rows/test_census_rows_text.py` fails a template that does.
`scripts/renderer/renderer_lib/cluster.py:bundle_ordering` builds the map with `build_k8s_dep_map` over the full k8s
`containers_list`, so a `--role` render gives a tag
the same toposort edges as a full one. The `<tag>-deferred` edges come from the tags the
render publishes, and the publish job renders every published tag. The edges are:

- **A tag's toposort edges.** `<tag>` depends on each member of its `build_k8s_dep_map`
  edges, whether or not the render names that member with `--role`.
- **An edge to a name that is no k8s tag fails the render.** The keys of the dependency map
  are every k8s tag. A `dependsOn` naming any other name would name a missing Kustomization,
  which fails every reconcile, so `kustomization_edges` in
  `scripts/renderer/renderer_lib/ordering.py` refuses it and the render writes nothing.
- **A `K8S_APPLIES_LAST` tag waits on the deferred applies.** It also depends on every other
  tag's `<tag>-deferred`, never its own, which depends on it.
- **`<tag>-deferred` depends on `<tag>`.** It also depends on the role that creates a
  namespace one of its documents names, by the same rule.
  `NAMESPACE_ROLE_VARS` in the same file maps `k8s_observability_namespace` to
  `observability`, so `headlamp-deferred` and `netpol-baseline-deferred` wait on
  `observability`.
- **`cluster-vars`**, for a substituting directory, as above.
- **`homelab-namespace`**, for a tag with a document in `k8s_namespace` in any of its
  directories. `bundle_ordering` passes that name, and the tag's `-snapshot`, `-prepull` and
  `-precheck` Kustomizations copy the edge with the tag's others. The shared kind is in every
  bundle, so the edge never names a missing Kustomization.
- **An edge to a suspended tag is dropped.** An edge to a Kustomization of a tag whose role
  sets `flux_suspend: true` is left out, and the annotation `homelab/suspended-deps` lists it. netpol-baseline's edges to every `<tag>-deferred` drop
  the same way, and so do the edges among the suspended tag's own Kustomizations. The PR that
  removes the key restores every edge in the same render. The suspended set is read over
  every flux-owned role, so a `--role` render drops the same edges.

`dependsOn` lists the names in sorted order. A cycle among the edges refuses the render, since
Flux would hold every Kustomization on it at `DependencyNotReady`. An edge governs from the
revision after the one that adds it, so a PR that adds an edge does not also change the
dependent's render. `scripts/renderer/renderer_lib/ordering.py` derives the edges, and
`scripts/renderer/tests/bundle/test_renderer_bundle_ordering.py` holds the rules.

### Restart triggers: `checksum/restart`

The renderer stamps the annotation `checksum/restart` on the pod template of each restart target of a
flux-owned tag, and Kubernetes rolls the pod when the value moves.
`scripts/renderer/renderer_lib/restart.py` holds the rule.

- **Every workload is a target by default.** A Deployment, DaemonSet or StatefulSet that
  reads a ConfigMap or Secret of its own render gets the annotation, and no role has to name
  it. pihole's instance 2 gets its annotation in `pihole-deferred`, which waits on `pihole`,
  so a shared ConfigMap edit rolls instance 2 only after instance 1 is Ready.
- **A builder opts a workload out with `NO_RESTART`.** The constant maps each workload name to
  the reason a config change must not roll it, as CoreDNS's does. The renderer
  refuses an entry without a reason
  (`scripts/renderer/tests/manifests/test_renderer_restart.py::test_an_opt_out_without_a_reason_is_flagged`).
- **A builder lists another role's Secret in `OUTSIDE_SECRETS`.** The constant maps the Secret
  name to the secrets it holds, because the render the value hashes does
  not include that Secret.
- **The value is per workload.** It is one SHA-256 over the ConfigMaps and Secrets
  that the workload's own pod template names through `envFrom`, `env[].valueFrom` or
  `volumes`, each re-serialised in canonical form. It also covers the ciphertext digest of
  every secret those objects reference, a ConfigMap's included: traefik's static
  ConfigMap holds `${email}`, whose text does not move when the key rotates. A YAML comment
  edit moves nothing, and a rotated key moves the value of each workload that reads it, in
  the revision that carries its new ciphertext.
- **Secrets are hashed in placeholder form,** so the annotation exposes no plaintext. A
  Secret that ships whole contributes the digest of each secret in it, never the ciphertext.
- **A stub render stamps the same value.** It hashes the placeholder-form documents too,
  never its own stub output.
- **A workload that names no ConfigMap or Secret gets no annotation.** bento-pdf's is one.
- **The render refuses** a `NO_RESTART` name that is no rendered Deployment, DaemonSet or
  StatefulSet, and a secret that has no file. Either would leave a workload
  that a rotation never rolls.

The stamp inserts one block of lines at the place the YAML parser marks, and keeps every other
byte of the file. A re-serialised document would drop the quotes around a `"${key}"` and change
the type Flux substitutes into it.

Two tests keep the annotation honest:

- **The outside-role reference test**, in `scripts/renderer/tests/manifests/test_renderer_restart.py`,
  fails when a flux-owned pod template names a Secret or ConfigMap that its own role does not
  render. The annotation sees only the role's own render, so such a reference would roll
  nothing. peanut is its named member.
- **The restart fleet test**, `scripts/renderer/tests/manifests/test_renderer_restart_fleet.py`,
  renders observability and pihole. It fails when a workload of either that reads a ConfigMap
  or Secret carries no `checksum/restart`, pihole's deferred instance included.

### Secrets that ship whole

Flux cannot substitute a value of several lines, or one that is all digits and stands alone in
its field. Such a secret has a file in SOPS's binary format, `secrets/values/<name>.sops.bin`
(`scripts/lib/secret_store.py`), and reaches the cluster without a placeholder. The role lists
the Secret that holds it in `render_sops_manifests`.

- **The file is copied byte for byte.** For a published tag whose role lists
  `render_sops_manifests`, the renderer copies each file into `cluster/<tag>/` and adds a
  `secretGenerator` entry to that directory's `kustomization.yaml`. The entry carries the
  Secret's name, namespace, type and labels, and one `<field>=<name>.sops.bin` line per field.
- **The tag's Kustomization gets `decryption`**, provider `sops` with the Secret `sops-age`,
  exactly when its role lists `render_sops_manifests`. `kustomize-controller` decrypts
  nothing without it (contract C3, *Per-role fields*).
- **`kustomize-controller` decrypts each file before `kustomize` generates the Secret.** It
  takes the file's format from the field's name, not the file's. It reads a field that ends in
  `.json` as SOPS JSON, and the Secret then holds something other than the value. So
  `sops-manifest-entries` refuses such a field name.
- **Substitution cannot change the value.** A generated Secret holds base64, which has no `$`.
- **The publish job's `ciphertext` step covers the copies**, because each has `.sops.` in its
  name under `out/cluster/`.

`scripts/renderer/tests/bundle/test_renderer_bundle_sops.py` holds the pair: vault-mcp with
a fixture file gets the copy, the generator and `decryption`, and bento-pdf beside it gets none.

**Each value arrives byte for byte.** CI's `sops-manifest-type-proof` job measures that in a kind
cluster running the vendored controller images. Its green half ships `0123`,
`9007199254740993` (2**53 + 1, which a float64 cannot hold) and a value of several lines, and
compares each field of the live Secret with what went in. Its red half gives one field a name
ending in `.json`, and must fail or bring that value back changed. The job runs on a PR that
touches the flux pin, the SOPS pin, the registry image pin, the code that writes or attaches the
files, or `.github/workflows/ci.yml`.

### Shared kinds and reserved names

A Kustomization that belongs to no deploy tag is a shared kind. `SHARED_KINDS` in
`scripts/renderer/renderer_lib/bundle.py` names every one. D3.3a added the first,
`cluster-vars`. A shared kind publishes `flux/<name>.yaml` and `cluster/<name>/`, and the
census fails a bundle that lacks either. Each member needs a footprint rule in
`FOOTPRINT_RULES` there, which names the tags its files count for, and
`test_every_shared_kind_has_a_footprint_rule` fails a member without one.

`cluster-vars` delivers the Secret `homelab-cluster-vars` that a substituting tag's
`postBuild` names:

- `cluster/cluster-vars/` holds a byte copy of `secrets/values/<name>.sops.env` for each secret
  a published tag substitutes, and a `kustomization.yaml` whose `secretGenerator` makes
  `homelab-cluster-vars` in `flux-system` from them, with no name suffix.
- `flux/cluster-vars.yaml` sets the same fields as a tag's Kustomization, no `postBuild`, and
  `decryption` with provider `sops` and the Secret `sops-age`, the cluster's age key.
  Flux decrypts the copies with that key in the cluster. CI holds no key, so the bundle stays
  ciphertext until it reaches the cluster.
- Every bundle carries the kind, whichever tags it publishes. A tag that names a secret with no
  file fails the render under the `known-key` rule, so a deleted file cannot drop a value from the
  Secret unnoticed.
- Its footprint rule counts its files for every substituting tag, so a change to one secret
  the cluster reads moves each such tag's `footprint` and no other tag's.
- `promote.py verify` expects `flux/cluster-vars` like a tag's status whenever the kind's
  footprint moves, its first promotion included.

`homelab-namespace` is the only writer of the `homelab` Namespace and its LimitRange
(`scripts/renderer/renderer_lib/namespace.py`, D5 step 30):

- `cluster/homelab-namespace/` holds the Namespace `k8s_namespace`, labelled with
  `k8s_psa_labels` and `kustomize.toolkit.fluxcd.io/prune: disabled`, and the LimitRange
  `default-container-limits` from `k8s_default_limitrange` with `type: Container`. An empty
  `k8s_default_limitrange` renders no LimitRange, and the kind's prune then deletes the live one.
- `flux/homelab-namespace.yaml` sets a tag's fields and no edge. Its `deletionPolicy: Orphan`
  keeps both objects if the kind leaves the bundle, as a revert of D5's namespace PR makes it.
- Its footprint rule counts its files for every flux-owned tag, because both objects admit
  every tag's pods.

Every `cluster` render refuses a deploy tag named `homelab`, the root's name, after a
`SHARED_KINDS` member, or after a member of `RESERVED_NAMES`, the literal list beside it. It
also refuses a tag ending in `-deferred`, `-snapshot`, `-prepull`, `-precheck` or `-verify`. `RESERVED_NAMES` holds
`soak` and `homelab-namespace`, D5's shared kinds. Both are rendered and in `SHARED_KINDS`
(*The soak Job*, and `homelab-namespace` below). The suffixes keep a tag's Kustomization from colliding with another tag's per-tag kind.
The publish census refuses a published tag that takes any of these names as well.

### `digests.json`

The renderer computes `digests.json` in its own process. It maps each published tag and each
shared kind to two SHA-256 digests:

- `own` covers `cluster/<name>/` alone.
- `footprint` covers every path that counts for the name: the tag's own directories, with
  each per-tag suffix stripped, its `flux/<tag>.yaml`, and the files of each shared kind
  whose rule lists the tag.

A published tag's object also holds two fields (D5.1a2):

- `claims` lists the snapshot claims the tag's role declares in
  `k8s_autodeploy_snapshot_pvcs`, sorted. The publish census's `-snapshot` rule reads the
  same function, `scripts/lib/k8s_roles.py:role_defaults`.
- `suspended` is true when the tag's rendered Kustomization sets `spec.suspend: true`.

`flux/kustomization.yaml`, `digests.json` itself and `images/` count for no name. Any other
path that no rule claims lands under `_unclassified`, with the same two digests and a `paths`
list. `land.sh`'s wait reads `footprint` through `scripts/deploy_tools/changed_set.py`, and a
change under `_unclassified` counts as every name changed. The docstring of
`scripts/renderer/renderer_lib/bundle.py` defines the classification.

### The publish census

`promote.py check-bundle out` fails the rendering job before gitleaks and before the push. It
computes its allowlist from the inventory, `SHARED_KINDS` and the published tags' roles,
never from the render, so a renderer bug cannot widen it. Each per-tag kind has its input:

- `-deferred` when the role's builder defines `deferred(ctx)` (`deferring_tags`);
- `-snapshot` when the role's defaults declare a non-empty `k8s_autodeploy_snapshot_pvcs`;
- `-verify` when the role's builder defines
  `verify(ctx)` (`verifying_tags`, which reads the same `ships_jobs` the renderer reads), or opts a CronJob into a gate Job with
  `flux_cronjob_gates` (`RoleDefaults.cronjob_gates`). sonarr, radarr, n8n, prowlarr and media-volume do
  the first; karakeep, configarr and n8n do the second.

It fails when:

- `flux/` lacks a file for a published tag or a shared kind, or holds any other file;
- `flux/kustomization.yaml` omits a file in `flux/`, or lists one that is not there;
- `flux/<name>.yaml` breaks the per-file rule. The file must hold exactly the Kustomization
  `<name>` applying `./cluster/<name>`, followed by each per-tag kind its inputs call for, in
  the order `-deferred`, `-snapshot`, `-verify`, each applying `./cluster/<name><suffix>`.
  An extra document, or a kind the inputs do not call for, fails. A shared kind's file holds
  exactly its own Kustomization;
- a published tag or a shared kind has no `cluster/<name>/`, or a per-tag kind its inputs
  call for has no `cluster/<name><suffix>/`;
- a published tag takes a reserved name;
- a published tag's role cannot be read, or its `k8s_autodeploy_snapshot_pvcs` is not a
  literal list;
- `digests.json` is missing or names another set.

### The tag rule

`promote.py check-bundle out --against-prod` also compares the bundle's tags with those of the
bundle at `prod`, which the step pulls from GHCR. `scripts/deploy_tools/tag_rule.py`
refuses the publish when:

- a tag at `prod` is missing while its role directory stays;
- `flux` is missing, whatever `prod` holds;
- a tag at `prod` is missing and its render there holds a PersistentVolume, whether or not its
  role directory stays. C3 gives PersistentVolumes no prune exemption
  (`docs/archive/contracts.md`, *Wider prune exemptions*), so media-volume cannot
  be renamed or retired while it renders `media-data`;
- the pull of `prod` fails.

`prod` moves only on promotion, so a refusal persists through later unrelated commits until the
tag returns or its role directory goes. The first line refuses a tag that
leaves the bundle while its role stays (*A Flux-owned service stays Flux-owned*). To retire a service, remove its entry and its role in
one PR (*Retiring a flux-owned service*). A registry with no `prod` is the first run, and only
the `flux` line applies. A `prod` that reads absent while `last-good` exists is a failed pull,
which refuses the publish. The rule reads `last-good` only when `prod` reads absent, so a 404 on
`last-good` alone blocks no publish. Arm 6 of the render-diff gates runs the same rule on a pull
request against the base render, so a PR usually fails before it merges.

### The publish gates

`check-bundle` runs three gates beside the census, in
`scripts/deploy_tools/bundle_gates.py`. Each refusal prints one line that opens with the
gate's name.

- **source**: the gate judges each Kustomization document in `flux/<tag>.yaml` against its
  own `spec.path` directory, so `<tag>-deferred` is judged against
  `cluster/<tag>-deferred/` (#5172). A document with no `postBuild` applies a directory that
  holds no `${K}` whose `K` is a secret's name. Flux would not substitute such a reference.
  The gate pairs each `$$` first, as Flux does, so `$${K}` and a shell `${HOME}` pass. A
  document with `postBuild` may name in `substituteFrom` only a Secret that a `secretGenerator` in
  the bundle makes. The `cluster-vars` kind generates `homelab-cluster-vars`, the one Secret
  a tag's `postBuild` names. The gate also fails a published tag or a shared kind whose file
  holds no Kustomization, and a document whose `spec.path` is not a directory under
  `cluster/`.
- **host**: every `Host(...)` in an IngressRoute ends in `.<domain>`, the literal that
  `estate/vars.yml` defines. A `${domain}`, a `stub-domain` and a
  hand-written host each fail. While bento-pdf is published, its `.local.` route is the
  gate's named member, and the gate fails when that route holds no matching Host rule.
- **no-stub**: no file in the bundle holds an R1 stub value, `stub-<key>` for a secret's name.
  The gate decodes each Secret's `data` before it searches.

### The Job census

A Job Flux applies runs again whenever its object comes back: after a TTL deletes it, and
after a reset or a revert restores an older bundle. A changed spec under the same name fails
the apply, because a Job's pod template is immutable. The census in
`scripts/renderer/tests/_job_census.py` holds every Job in the bundle to these rules, and
`test_renderer_job_census.py` runs it over the live bundle in CI.

- **Kind.** Each Job's `homelab/job-kind` annotation names its kind, and its directory must
  admit that kind. `<tag>-snapshot/` admits `snapshot`, `soak/` admits `soak`, and
  `<tag>-verify/` admits `verify` and `mutation`. No other directory holds a Job.
- **No TTL.** No Job sets `ttlSecondsAfterFinished`. Prune deletes a Job once its name leaves
  the bundle.
- **Name.** Each name ends in `-<digest8>`, the first 8 hex digits of the SHA-256 of the
  Job's `spec` as sorted-key JSON (`job_spec_digest8` in
  `scripts/renderer/renderer_lib/digest8.py`). The spec holds no `${...}` placeholder,
  because Flux substitutes it after the digest is taken. A substituted value reaches a Job
  through a Secret.
- **Script delivery.** Every container runs `python3 <mount>/<script>.py`, where `<mount>`
  mounts a ConfigMap whole and `<script>.py` is one of its keys. No `-c`, no `-m` and no
  shell. The one exception is the pre-pull Job's fixed no-op (*The pre-pull Job*). Each ConfigMap a Job mounts ends its name in `-<digest8>` of its content
  (`configmap_digest8`). The Job's spec names the ConfigMap, so a script fix renames the Job.
  A builder ships a script with `scripts/renderer/builders/payload.py:role_scripts`, which reads
  the script's imports and adds each module they reach
  (`scripts/lib/import_closure.py:closure`). To give a script a shared module, import it. An
  import that would not ship fails the render.
- **`backoffLimit`.** Every Job sets one: 1 for a snapshot Job, 3 for a pre-pull Job (*The
  pre-pull Job*), 0 for a soak or verify Job, and a mutation Job's own value, with its reason
  beside it.
- **Rerun safety.** A mutation Job carries `homelab/rerun-safe`, naming as `<path>::<test>`
  the test that runs it twice and finds the second run changes nothing.
- **Connections.** A Python script in a ConfigMap the Job mounts opens every connection
  through `open_url` in `scripts/renderer/job_files/flux_job_connect.py`, shipped
  byte-identical beside it. A script imports only the modules in the census's
  `ALLOWED_IMPORTS`, none of which can connect, and the modules shipped beside it, which the
  census reads too. It builds its request with the helper's `Request`. It reads from the helper only the names in its `__all__`, reaches `urllib` only
  through `urllib.error` or `urllib.parse`, and never touches `sys.modules`, so it cannot walk
  through an allowed module to `urllib.request` or `socket`. It uses neither the helper module
  nor `urllib` as a value, and reads no double-underscore name such as `__globals__`. The helper retries a refused or timed-out connect for 60
  seconds, because kube-router can refuse a new pod until it learns its address. It never
  retries an answer, so a flaky check fails rather than passing on its second try.
- **Fences.** A Job's pod is a caller like any other, so each fenced Service it dials needs a peer
  that admits the Job's labels. Land the peer before the Job. No test checks this.
- **API calls.** `scripts/renderer/job_files/flux_job_kube.py:Kube` is the shared API-server
  client. The
  `pod-scripts-share-one-kube-client` row (`tests/repo/_kube_client_row.py`) fails a pod script
  that reads the ServiceAccount token without it.
- **Parsing.** A script that reads EndpointSlice readiness or a Prometheus query
  parses it through `scripts/renderer/job_files/flux_job_parse.py`. `parse_prom_result` raises on a `"data": null`, so a malformed
  answer never reads as an empty one. `parse_prom_vector` also types an instant query's
  samples. `EndpointState` keeps an absent `ready` apart from an explicit `true`, so each
  script states which of the two it counts as ready.

**A CronJob that a gate Job cannot copy is gated on its schedule.** The restore drill is one:
a copy of it runs a real restore beside the scheduled one. Such a role goes in
`UNGATED_BY_DESIGN` in `tests/deploy/test_cronjob_only_roles_include_the_gate.py`, and
its CronJob carries the annotation `homelab/gate: schedule`. That test holds the two sets
equal. `probe.py health` passes a marked CronJob with no Job for one schedule period after Flux
first applied the revision, and fails it after that
(`scripts/diagnostics/probe_lib/health_cronjob.py:format_schedule_gated`, #6128).

### The pre-pull Job

A `Recreate` Deployment stops its old pod before the new pod's pull starts, so a large image
from a slow registry is an outage as long as the pull. GHCR served both nodes at 0.21-0.51
MB/s on 2026-10-17 and at 44-98 MB/s on 2026-10-24 (#5654). At the slow rate, code-server's
851 MB re-pull after a base bump is about 50 minutes down (#5525).

A role that sets `flux_prepull_timeout` in its `defaults/main.yml` gets
`cluster/<tag>-prepull/` and the Kustomization `<tag>-prepull`
(`scripts/renderer/renderer_lib/prepull.py`). The directory holds one Job per distinct
placement among the tag's Deployments and StatefulSets. A placement is the pod's
`nodeSelector`, node affinity and `tolerations`, and the Job copies it, so the scheduler puts
the Job where it would put the workload. A workload that names no node by
`kubernetes.io/hostname` fails the render. Each Job runs one container per distinct image those
workloads run, with `imagePullPolicy: IfNotPresent` and a script that exits at once, so the
Job completes when the kubelet holds every image. `<tag>` depends on `<tag>-prepull`, so the
old pod keeps serving through the pull and the rollout pays only the container start.

A role that also sets `flux_prepull_workloads` scopes the Jobs to the Deployments and
StatefulSets it names (`scripts/renderer/renderer_lib/ordering.py:prepull_workloads`, #5875).
Only those must name a node and carry `sh`, and a name the render lacks fails it.
observability names Grafana alone: its 482 MB image is the role's one large pull, while
Loki, Tempo and kube-state-metrics pin no node and ship no shell.

- **The wait moves, it does not go away.** `<tag>-prepull`'s `timeout` is the role's
  `flux_prepull_timeout`, and it holds a
  `kustomize-controller` worker for the pull. It sits on `verify`'s chained timeout like any
  other Kustomization, so the pull's budget stays on the critical path. What changes is
  that the service keeps serving through it.
- **The Job has no deadline.** A slow pull never fails a Pod, so a deadline is the only way
  the Job could fail. Flux never re-runs a failed Job under the same name, so every later
  revision that kept the image would hold `<tag>` at `DependencyNotReady`. Without one, a
  pull that outlasts the `timeout` costs that revision its verdict, the Job keeps pulling,
  and a later retry applies `<tag>`.
- **The Job retries a failed Pod three times** (#5552). A Pod can fail without a deadline: the
  kubelet evicts it under disk pressure, or a node reboot interrupts the pull. With no retry,
  either one left a Failed Job that held `<tag>` at `DependencyNotReady` for every revision
  that kept the image, until a new content tag renamed the Job. An image without `sh` fails
  every attempt, so that Job still fails, about a minute later than before.
- **A revision that keeps the images keeps the Job.** The Job's name carries a digest of its
  spec, image refs and placement included, so only a content-tag change runs a new pull.
- **The Job and the pod are scheduled separately.** A node cordoned between the two sends the
  pod elsewhere, and there the rollout pays the cold pull. The rollout's own budget stays the
  backstop for that case.
- **Every image the Jobs pull must carry `sh`.** Each container runs `sh /opt/prepull/prepull.sh`, a
  mounted script that echoes one line. It is a shell script because n8n's image and the
  `alpine` init container of its runners carry no `python3` (#5546), and a container that
  cannot start fails the Job. The census's script-delivery rule admits the shell form only in
  a pre-pull Job, and only when the script is byte-identical to `SCRIPT` in `prepull.py`.
- **Kubelet image garbage collection can still remove the image** between the pull and the
  rollout if the node passes its disk high-water mark, which the rollout budget also covers.

Every flux-owned role with a `Recreate` Deployment on a large image sets it. Nine roles set it:
code-server, n8n, airflow, home-assistant, valheim, jellyfin, karakeep, observability and `crowdsec`
(#5525, #5546, #5855, #5858). The bundle holds a `<tag>-prepull` Kustomization for each, and
`scripts/deploy_tools/bundle_census.py:prepull_tags` reads the full list from the tree. Docker
Hub served a 420 MB layer at 23.5-53.8 MB/s on 2026-10-22 (#5867). GHCR's rate swings by two
orders of magnitude. It served daniel-box at 0.15-0.45 MB/s from 2026-10-17 to 2026-10-19, and
at 44-98 MB/s on 2026-10-24, the same as Docker Hub (#5654). A GHCR role's budget is sized for
the slow case, most of an hour, because a budget sized for the fast case fails every revision
during a slow week. A Docker Hub role's budget stays minutes.

### The snapshot Job

A flux-owned role that declares `k8s_autodeploy_snapshot_pvcs` gets the Kustomization
`<tag>-snapshot`, which `<tag>` depends on. It holds one Job, `snapshot-<tag>-<spec digest8>`,
in `flux-system`, which runs `scripts/renderer/job_files/flux_snapshot.py`
(`scripts/renderer/renderer_lib/snapshot.py` renders it). The Job's spec carries the role's
`digest8`, the first 8 hex digits of the tag's `own` digest in `digests.json`, so every change
to `cluster/<tag>/` renames the Job and Flux runs it again before the change applies.

- **The snapshot name** is `autodeploy-<tag>-<digest8>-<claim>-<token>`, the shape
  `volume-snapshot` writes. `<claim>` drops a leading `<tag>-`, and `<token>` is the UTC time
  the Job's pod starts. `volume-revert` reads these snapshots with
  `volume_revert_sha=<digest8>`. The render fails when the longest name could pass 63 bytes,
  and the Job checks again before it creates anything.
- **The same version keeps its snapshot.** When a volume's newest `autodeploy-<tag>-` snapshot is
  ready and carries this `digest8`, the Job keeps it, and creates and prunes nothing for that
  claim. A change to the Job's own script or image therefore runs every Job once and costs no
  recovery point. When the snapshot list cannot be read, every claim takes a snapshot.
- **One copy is from before the app's last update.** Each snapshot records the app image of the
  revision it precedes in the annotation `homelab/app-image`, and the prune spares the copy at
  the last change of it. `k8s/roles/volume-snapshot/CLAUDE.md` has the rule and how the app's
  image is chosen. A kept snapshot that lacks the annotation gets it.
- **The checks.** The Job resolves every claim, and reads the snapshot-space cap of each one
  that needs a snapshot, before it creates any. A cap fails the Job only when the volume's
  numbers say it is full; an empty or `"0"` cap, or a failed read, counts as uncapped. Then,
  per claim, it creates the snapshot, waits up to `volume_snapshot_timeout` for `readyToUse`,
  checks the listing holds the snapshot it created, and prunes the claim's `autodeploy-<tag>-`
  snapshots to `volume_snapshot_retain`, floor 3. A `markRemoved` CR never counts toward the
  window.
- **An existing CR of the same name fails the Job.** The Job never adopts it, because it is
  another run's recovery point or a `markRemoved` one. The one retry (`backoffLimit: 1`)
  starts at least a second later, so it takes another token.
- **A new claim is skipped.** A PVC absent live and absent from `<tag>`'s `status.inventory`
  is new in this revision: `<tag>` has never applied it, so it holds no data. The Job logs
  the skip with the claim's name and passes, and `<tag>` then creates the claim. On a tag's
  first apply `<tag>` has no inventory, so every absent claim is new. A PVC the inventory
  lists and the cluster lacks fails the Job, naming the PVC, because a claim that held data
  is gone.
- **A failed Job stays failed.** Flux never re-runs a Job under the same name, so after both
  tries fail, `<tag>-snapshot` stays not Ready and `<tag>` waits. Two things clear it: the
  role's next revision, which renames the Job, or deleting the failed Job once its cause is
  fixed, after which Flux creates it again (operator-only, because the agent's `kubectl` is
  read-only).
- **RBAC.** The ServiceAccount `snapshot-<tag>` may create, list, patch and delete Snapshots and
  read Volumes in `longhorn-system`, and read the `<tag>` Kustomization. A ClusterRole lets it read
  the claims' PVCs by name and every PV. The PVC grant is cluster-wide because a Role in a
  namespace `<tag>` creates would fail the snapshot's apply on the tag's first revision.

### The soak Job

Every bundle carries the shared kind `soak` (`scripts/renderer/renderer_lib/soak.py`). Its
Kustomization holds one Job, `soak-<spec digest8>`, in `flux-system`, which runs
`scripts/renderer/job_files/flux_soak.py` against R, the commit the bundle was rendered
from. The Job's exit is the `flux/soak` status.

- **No `dependsOn`.** The Job waits at run time until every Kustomization R changed reads
  Ready with `lastAppliedOriginRevision` at R, less the dependents that were failing before R
  (*A fault older than R*). A suspended tag is outside its scope, and the
  Kustomization's `homelab/suspended-deps` annotation names the suspended tag's
  Kustomizations. Each poll of that wait re-reads `homelab`, and the Job exits 1 once it
  no longer holds R, as after a reset (#5704). `kustomize-controller` runs one worker more than the rollout width, because
  the soak holds one from the start of the rollout.
- **The scope settles when the root reads Ready at R.** `digests.json` keys no reserved-suffix
  name, so the live list decides those. Until the root has applied and pruned R, that list
  holds a Kustomization R removes and lacks one R adds (#7088). So each poll takes the
  changed set from a fresh list, and the wait also requires `homelab` to read Ready at R.
  `kustomize-controller` writes that status after the root's apply and prune. A revision
  whose first read names no service still exits at once.
- **R's SHA moves the Job, not the footprint.** The Job's arguments carry R's SHA, so its name
  changes on every commit. `digests.json` records `soak` over a render at an all-zero SHA, so a
  docs-only commit still has an empty changed set. `homelab_render.py cluster --revision`
  names R, and defaults to the checkout's `HEAD`, which the publish job pins.
- **W.** The Job first waits W, 90 s past the last Ready pod, whatever R changes. That is one
  60 s scrape and two 15 s rule evaluations, so a fault present at the last Ready is a pending
  alert when W ends. The operator chose it on 2026-12-25
  (`flux_soak.py:SCRAPE_AND_EVAL_SECONDS`, `DECIDED:`). They accepted the cost: a fault that
  starts after W pages but does not undo the deploy.
- **Past W.** When W ends, the Job judges the pods and reads the alerts that can fail it. With
  none pending it passes. With one pending it reads them again every 15 s, and ends when one
  fires, which fails R, or when none is pending. It then judges the pods again. An alert that
  starts after W counts only if another is still pending. The ConfigMap's `services.json` maps
  each published tag to the longest `for:` among the critical or `verify="true"` rules under
  `k8s/roles/observability/files/rules/` that can fire for it, and to the namespaces its tag
  renders into. A rule with no static `service` label counts for every tag. The Job stops
  waiting at the longest entry among the changed tags plus 90 s, counted from the last Ready
  pod. That is at least 210 s, because `IngressProbeFailedCritical` counts for every tag at
  `for: 2m`. An alert pending when W ends moves that limit to the end of its own hold
  (`flux_soak.py:wait_limit`). An alert still pending at the limit does not fail R. The operator
  chose this rule on 2026-12-24 (`flux_soak.py:next_pause`, `DECIDED:`).
- **A fault older than R.** The Job prints a fault that predates R as `soak: advisory:` and does
  not fail R for it. An alert already pending or firing at T0 is one. A container that restarts
  in a pod R created is another, when all three of these hold:
    - Prometheus shows the same container of the same Deployment in `CrashLoopBackOff` in the 11
      minutes before T0.
    - The old and new ReplicaSets hold the same pod template, less the Deployment's other
      `containers`. A checksum annotation that moved therefore counts as a change by R.
    - `last-good` has moved to a later revision since the old ReplicaSet was created. Otherwise a
      loop that a failed or superseded promotion introduced would pass under the next one.

  When the container was looping but another condition does not hold, R fails, and the message
  says why the soak cannot tell the two crashes apart. A DaemonSet's or StatefulSet's container
  always fails, because the Job may not read a ControllerRevision (`soak_prior.py`).

  The third kind is a dependent that was failing before R and still does not read Ready. Once only dependents are pending, the
  Job reads each one's last report of Ready True or False, and skips Unknown, which a running
  health check reports. It stops waiting for a dependent that had read False for 30 minutes
  (`soak_prior.py:FAILING_SECONDS`), both at T0 and when `homelab` last held `last-good`'s
  artifact. The 30 minutes keep out a dependent that is only queued behind the revision before R,
  because it reads False too and the series carry no reason. The second reading keeps a failure that a
  failed or superseded promotion introduced from passing under the next one
  (`soak_prior.py:failing_before`). `verify` excuses a dependent on its own record
  (*Verification*).

  Three faults that look older than R still fail it:
    - **A fault that starts between T0 and the workload's own rollout.** R may have caused it
      through a dependency that it changed first.
    - **A Kustomization whose own footprint R moved and that never reads Ready at R.** The Job
      fails at its Ready deadline before it judges any pod, whatever the Kustomization read before
      R. `verify` never excuses such a name either.
    - **A dependent that began failing under a revision that never passed.** `verify` may excuse
      it, because it reads only the status on `prod`'s commit. The soak fails R, because a pass
      would move `last-good` onto a failure that no soak has cleared.
- **Its timeout.** The Job starts beside the tags, so its wait for them to read Ready at R,
  `--wait-seconds`, is `chained_timeout.promote_timeout` over the bundle's other
  Kustomizations with every one counted as changed. The render cannot know which ones R
  changes, so a Job can outlast `verify` on a stuck change (*The timeout follows the chain*).
  `activeDeadlineSeconds` adds the fleet's longest soak wait, which is the map's
  largest entry plus 90 s, and a minute. The Job stops waiting on an alert before that
  deadline. The Kustomization's `timeout` adds another minute. With the eleven tags published on
  2026-10-17, that is 3210s, 3450s and 3510s.
- **RBAC.** The ServiceAccount `soak` may get and list `OCIRepository` and Kustomization objects in
  `flux-system`, and list its Events. The soak dates T0 from R's first store, A, by the earlier
  of two records. kube-state-metrics' `gotk_resource_info` series for `homelab` names the
  artifact's revision each scrape, so the last scrape that names another revision precedes A.
  source-controller's first `NewArtifact` Event for the artifact dates A exactly, but the API
  server often drops it. When neither record survives, T0 falls back to the earlier of the
  artifact's `lastUpdateTime` and the soak pod's creation, and a source-controller restart
  moves both past A. A ClusterRole lets it list pods and get and list ReplicaSets in every
  namespace. The grant is cluster-wide because `soak` has no `dependsOn` edges, so Flux may
  apply it before a tag whose first revision creates a namespace. A Role in that namespace
  would fail `soak`'s apply, and `flux/soak` would read `failure` (#5380).
- **Its base.** The flux role renders the `OCIRepository` named `last-good`, which follows the
  `last-good` tag with `homelab`'s `verify` block. The Job diffs R's `digests.json` against
  it, and widens to the fleet when it cannot.
- **It gates promotion.** A `failure` holds, and for a revision with no snapshot role resets
  `prod` (*Verification*). To read why a soak failed, read the failed Job's termination
  message, its `failed-services:` line. A pass prints the revision, the services it judged
  and the seconds from T0 to the last alert read, then the cluster's `event=deploy` annotation
  line, which Grafana reads through `observability_flux_deploy_annotation_expr`.

#### Ending a stuck soak

A soak that waits on a Kustomization runs until `--wait-seconds`, and `kustomize-controller`
holds every later promotion's `soak` behind it. The Job prints `soak: waiting for Ready at R:
<names>` to its log whenever the pending names change, so read the log first:

```bash
kubectl -n flux-system logs job/soak-<digest8>
```

A soak that prints `soak: waiting on pending: <alert> on <service>` is past W, and its own limit
ends it (*Past W*, above).

When a named Kustomization is broken, fix that. When you decide the wait cannot finish, ending
the Job is **operator-only**, because it needs `sudo k3s kubectl`:

```bash
sudo k3s kubectl -n flux-system delete pod -l job-name=soak-<digest8>
```

`backoffLimit: 0` then fails the Job, which ends the health check. The failure is a real
verdict on R: `flux/soak` posts `failure`, and `settle` acts on it as *Verification* describes,
the same as at the deadline. On 2026-11-04 that left `DEPLOY_HOLD` holding R's SHA and `prod` on
R. To go on, follow *Clearing a hold*.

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
`current`, and D2.6d's `PromotionStalled` alert pages after 2 hours. A later commit that carries the line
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
  `kustomize.toolkit.fluxcd.io/prune: disabled` passes. D5.1a2 stamps that label on claims;
  a claim rendered without it is pruned like any other object and needs the line.

A tag that leaves the render, because it lost its entry, is judged
like any other, so each object still in its base render needs a line. The arm reads the PR's own commits, which a squash merge need not copy, so it runs on pull
requests only. On master `decide` reads the same lines and applies both exemptions. The two
checks strip the suffix and read the prune exemption through `stem` and `prune_disabled` in
`scripts/deploy_tools/object_loss.py`, so they cannot judge the same drop differently (#5291).

## Retiring a flux-owned service

A flux-owned service retires through its own render, in this order:

1. **If the tag renders `<tag>-deferred`, `<tag>-verify` or `<tag>-precheck`, a first PR empties
   that kind's files.** These kinds keep `deletionPolicy: Orphan`, so their objects outlive a
   Kustomization that leaves the bundle. The builder's `deferred(ctx)`, `verify(ctx)` or
   `precheck(ctx)` writes the kind's files. Keep the function and each file name it returns,
   and map each name to an empty list, such as `return {"rbac-observability.yaml": []}`. The
   renderer writes a directory, and so a Kustomization, only for a kind that still has a file.
   The Kustomization then holds no object, and its inventory prune deletes the old ones.
   Deleting the function instead removes the Kustomization and leaves its objects behind, and
   so does a `verify` or `precheck` that returns `{}`. The renderer adds a gate Job to
   `<tag>-verify` for each `flux_cronjob_gates` entry. To remove a gate Job, the PR removes
   the entry and the CronJob it names together, because
   `tests/deploy/test_cronjob_only_roles_include_the_gate.py` and
   `tests/deploy/test_k8s_autodeploy_batch_gates.py` refuse a CronJob that renders with no
   gate. The CronJob's schedule therefore stops at this PR, before the rest of the service. A
   role whose only verify Jobs are gates gains a `verify(ctx)` that returns
   `{"job.yaml": []}`, which keeps the Kustomization. The PR also
   removes each alert rule, `netpol_from` peer and test entry that names a workload it stops
   rendering. An alert rule left behind can page once a CronJob's runs stop. The PR carries a `Removes-Object:` line
   for each object (*Removing an object on purpose*). A `NO_RESTART` entry that
   names an emptied workload goes too, because the renderer refuses a name with no workload in
   the render. `promote` must move `prod` to a commit
   that holds this PR, and the objects must read `NotFound`, before the next step.
   `scripts/validate/tests/renders/test_validate_cross_plane_retirement.py` renders the
   emptied form and the deleted function.
1. **The retiring PR removes the `containers_list` entry and the role.** It carries a
   `Removes-Object:` line for each object with no prune exemption in every directory the tag
   still renders: `cluster/<tag>/` and each suffixed kind, whose objects arm 3 counts for
   `<tag>`, including those `Orphan` keeps. The next bundle omits `flux/<tag>.yaml`, and the
   root prunes `<tag>`, whose finalizer deletes the objects of `cluster/<tag>/`. The Kustomization still exists
   when this PR merges, and the merge is what makes the root prune it. `land.sh` does not read
   the Kustomization before the merge.
   `<tag>-snapshot` and `<tag>-prepull` need no first PR. The renderer derives them from
   the role's claims and defaults, and both take the default deletion policy, so the root's
   prune of each deletes its objects with it. A `-snapshot` directory holds a
   ServiceAccount, Roles, RoleBindings, a ClusterRole, a ClusterRoleBinding, a ConfigMap and
   a Job, and a `-prepull` directory holds a ConfigMap and Jobs. Each is named
   `snapshot-<tag>` or `prepull-<tag>`.
   A tag retired before #7485 left these objects behind under `Orphan`, and the operator
   deletes them by hand (**operator-only**).
1. **Remove the service's router forward (operator-only).** When the service had its own forward
   from the internet, the operator deletes it in the router's settings. The same change removes
   the entry from the list in `docs/edge/external-dependencies.md`, *Router*.
1. **Delete the claim by hand (operator-only).** Prune never deletes a claim labelled
   `kustomize.toolkit.fluxcd.io/prune: disabled`, so the claim and its Longhorn volume
   outlive the retirement. Once the retiring PR is on master, and only when the data is no
   longer wanted, the operator deletes the claim with `kubectl delete pvc -n <namespace> <claim>`.
   The agent's ServiceAccount cannot run that write. A `longhorn`-class claim that the entry
   listed in `no_backup_claims` leaves the no-backup list with the entry. `longhorn-reconcile`
   then moves its volume to the `default` group, and `daily-backup` backs up that volume even
   while it is detached. To keep the volume out of B2, delete the claim after the `<tag>`
   Kustomization reads `NotFound` and before the next `daily-backup` run.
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
- a signature of a digest that this run deletes or that the listing no longer holds.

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

The first run shows whether the workflow's `GITHUB_TOKEN` may list and delete versions of a
package that the user account owns. If the run logs an HTTP 403, the operator grants this
repository the Admin role in the package's Actions access settings (**operator-only**).
Until then the prune deletes nothing, which costs storage only.

## Tokens

No agent token ever carries the `write:packages` scope. Pushing an artifact, signing it and
moving its `prod` tag belong only to the code-free `publish` and `tag` jobs, under each job's
own `GITHUB_TOKEN`. The `prune` job's `GITHUB_TOKEN` also holds `packages: write`, for its
deletes. That job runs only master's copy of `promote.py`, because it refuses any ref but
`refs/heads/master`.

The repository secret `PROMOTE_TOKEN` is a fine-grained token with Variables read and write
on two repositories, `DanielH2018/server` and `DanielH2018/dotfiles`, and a 90-day expiry.
`promote` reads `DEPLOY_HOLD` with it, and `tag` writes `PROD_DIGEST` with it. It never
starts a run: `settle` dispatches the follow-up `promote` run with its own `GITHUB_TOKEN`
under `actions: write`, because a `workflow_dispatch` is the one event that token may start a
run with. The flux role's `CLAUDE.md` has its rotation steps, and the
rotation registry's `external-90d` tier is the one its SOPS copy belongs on.

The repository secret `DEPLOY_DISCORD_WEBHOOK` holds the value of the SOPS key
`discord_alert_webhook`, the homelab's Discord alert channel. Only the `post` job reads it,
for the stateful hold's post, and that job holds `contents: read` alone. `promote.py` never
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

**HISTORY — Memory, an idle floor.** On 2026-10-13, with no source configured, `kubectl top
pod -n flux-system` read `source-controller` at 16Mi, `kustomize-controller` at 18Mi and
notification-controller at 24Mi, beside a 64Mi request each. That was the floor for a root
that applied nothing.

**HISTORY — Memory, following `prod`.** Later on 2026-10-13, three hours after the root first
followed `prod`, the working set was higher. The three controllers requested 192Mi in all,
64Mi each, and each was limited to 1Gi. The peak is the largest
`container_memory_working_set_bytes{namespace="flux-system",container="manager"}` over those
three hours:

| Controller | `kubectl top` at 03:46Z | Three-hour peak |
|---|---|---|
| `kustomize-controller` | 63Mi | 70.1Mi |
| source-controller | 24Mi | 29.8Mi |
| notification-controller | 27Mi | 27.8Mi |

**HISTORY —** `kustomize-controller` ran above its 64Mi request while it applied an empty
root. The node had room, and the 1Gi limit was about fourteen times the peak, so the request
stayed at 64Mi until a measurement under load.

**HISTORY — Memory, under full load.** On 2026-10-23 the operator deleted the
`kustomize-controller` pod, and its replacement reconciled about 115 Kustomizations from cold. A
promote in the same hour applied a new bundle revision to every Kustomization. Over that hour
`probe.py metric` read a peak working set of 174002176 B, about 166 MiB. The steady working set
is 145 to 155 MiB. The pod it replaced read a 24-hour peak of 176783360 B. The 63Mi to 70.1Mi
figure above was an empty root, so it understates the load by more than half.

## The first verify drill

**HISTORY — The drill ran on 2026-10-13.** The first dispatch was a false green: `verify-drill`
read Ready=True with its signature verified (#4820), because the drill ran at the commit
`prod` already carried and its digest equalled `prod`'s signed digest. The re-dispatch
pushed `sha256:5bac820c…bb97` unsigned. At 04:45:39Z `verify-drill` read Ready=False with
"failed to verify the signature using provider 'cosign keyless': no signatures found," and
`homelab` stayed Ready. `deploy-errors` posted nothing to Discord, because it names only the
OCIRepository `homelab`. `FluxNotReady` stayed quiet for the same reason, and
`ALERTS{alertname=~"Flux.*"}` returned no data. The lever then went back to `false`.
