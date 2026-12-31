# loki-homelab — the cluster log store (separate from observability's Loki)

Grafana Loki plus a Grafana Alloy DaemonSet
(`k8s/roles/loki-homelab/builder.py:alloy`) that ships every pod's logs to it.
Deliberately separate from the `observability` Loki: merging would give the
verbatim-prompts store this role's LAN route
(`k8s/roles/loki-homelab/builder.py:read_route`), which it must not have. The role's manifests
render through that builder (`docs/deploy/homelab-render.md`, *A role's builder*), and
`loki.yaml` and `config.alloy` stay text templates under `templates/config/`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=loki-homelab` gates the rollout
- **Images:** `grafana/alloy` (`loki_homelab_k8s_alloy_image`), `grafana/loki`
  (`k8s_loki_image`)
- **Route:** `loki-homelab.local.<domain>` (no browser page, LAN only), no Authelia
- **Claim:** `loki-homelab-data` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

## A new rule file joins `loki_homelab_rule_groups` in the same commit, and a rules edit restarts nothing

Loki's ruler evaluates the LogQL rules in `k8s/roles/loki-homelab/files/rules/` and sends each
firing alert to Alertmanager in the observability namespace, on its Service at port 9093
(`k8s/roles/loki-homelab/templates/config/loki.yaml.j2`).

- **A new rule file joins the list in the same commit.** The builder names each file rather
  than globbing, so a file the list omits never reaches the ruler. The `validate-alert-rules`
  hook fails when the files, the list and the rendered keys disagree
  (`scripts/validate/tests/alerts/test_validate_alert_rules.py::test_a_loki_rule_file_the_list_does_not_name_is_flagged`),
  and it parses every expression with `lokitool`
  (`scripts/validate/tests/alerts/test_validate_alert_rules.py::test_a_lokitool_rejection_of_a_loki_rule_file_is_flagged`).
- **A rules edit restarts nothing.** The ruler re-reads its rule directory every minute, and an
  unchanged group keeps its `for:` state. So `scripts/renderer/renderer_lib/restart.py:RELOADED_IN_PLACE`
  names the rules ConfigMap, and the restart checksum skips it
  (`scripts/renderer/tests/manifests/test_renderer_restart_fleet.py::test_a_log_rule_edit_moves_no_restart_value`).
  An edit is live a few minutes after the deploy, once the kubelet has refreshed the mount. To
  see that it loaded, read `loki_ruler_config_updates_total`, which rises by one.
- **The ruler keeps the old rules when it cannot parse a file.** It logs `unable to list rules`,
  and `loki_ruler_config_last_reload_successful` stays 1, so no metric shows the fault. The
  `lokitool` check above refuses such a file before the merge.
- **`for:` starts again at each restart.** Loki 3.7.11's ruler cannot restore the `for:` state of a
  rule that carries labels. To require a long hold, repeat the expression at earlier `offset`s, as
  the `WarningUnresolved` rule in `homelab-logs.yaml` does.
- **The ruler's alerts never reach `ALERTS`.** It writes that series only to a remote-write
  target, and Prometheus runs without a remote-write receiver. So `probe.py health
  loki-homelab` cannot see a log rule's alert; read the ruler's own `loki_prometheus_*`
  metrics instead. Their history is `homelab_log_alert`, which monitor-bridge copies from the
  ruler's alerts API (`k8s/roles/monitor-bridge/files/log_alerts.py:firing`), so a Loki upgrade
  that changes that API ends the history, and the 48-hour page for the log warnings that
  `WarningUnresolved` reads from it.
- **Prove a new rule against live Loki before it pages.** LogQL has no `promtool test rules`,
  so run the expression with `probe.py loki-query`. For a rule with a line filter, count its
  matches over a window known to hold matching lines, because a mistyped filter reads as a quiet
  week.
- **The group interval sets the query load.** `homelab-logs` evaluates every 5m
  (`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`), the
  monitor-bridge `INTERVAL`, rather than Loki's 1m default. Each evaluation is a range query
  on this Loki.
- **The tenant directory is a ConfigMap mount.** `k8s/roles/loki-homelab/builder.py:rules_configmap` writes
  the `loki-homelab-rules` ConfigMap, one key per group in `loki_homelab_rule_groups`
  (`k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_rule_groups`). The
  Deployment mounts it at `/etc/loki-rules/fake`, because `fake` is the tenant Loki uses when
  `auth_enabled` is false. The ruler's scratch copy, `rule_path`, sits on the claim.

## A `stage.match` selector in Alloy takes line filters only, never a parser stage

Alloy's match stage rejects a selector with a parser stage such as `| json`, which Loki
accepts, and that crash-loops the DaemonSet. The `validate-alert-rules` hook boots the pinned
Alloy on the rendered config (`scripts/validate/alert_rules.py:run_alloy_load`), because
`alloy validate` never builds the components and misses an error only the build finds.

## The `job` label values are not this role's to choose; `loki_streams` renders them

They render from `loki_streams` in
`estate/vars.yml`, shared with the Pi's log forwarder and with every selector that reads them.
`tests/services/scraping/test_loki_stream_labels.py` fails when an emitted value
and the consumers' values drift apart.

## A `stage.replace` redacts the capture group only, and each stage is prospective

Each `stage.replace` stage redacts credentials on the way in and substitutes the
capture group only, so the rest of the record survives. The credential patterns it covers are
in `k8s/roles/loki-homelab/docs/loki-homelab-pipelines.md`, with the tests that run them.
Each stage is prospective: a record shipped before it still carries
the value for the 744h retention window. `kubectl logs` shows what the container printed, because
Alloy reads the pod's log file and never rewrites it.

**To remove a leaked value from stored lines, turn deletion on for one request.** Both Loki stores
set `deletion_mode: disabled`, so their delete API answers 403.

1. Rotate the value first. The deletion is only clean-up.
2. Land a PR that sets `deletion_mode: filter-and-delete` in that store's `loki.yaml.j2`.
3. Post one request to `/loki/api/v1/delete` with a selector and a line filter that match only the
   leaked lines, and wait until a GET of the same path reads `processed`.
4. Land the revert. Each of the two landings restarts that Loki.

## The host stage only extracts the `program` label and adds no stage, so the line stays untouched

The
`loki.process "host"` stage extracts the rsyslog tag from syslog and authlog lines.
It runs only `stage.regex` and `stage.labels`, because the host rules' line filters and the `event=`
logfmt queries read the raw rsyslog line. `tests/k8s/alloy/test_alloy_labels_host_program.py` fails on a missing
label or an added stage.

## Pod lines carry a `level` structured-metadata field, never a label

The last stages of
`loki.process "pods"` file the line's own level token as `debug`, `info`, `warn`,
`error` or `fatal`. A line with no token carries no field.
`tests/k8s/alloy/test_alloy_tags_pod_log_level.py` runs the rendered stages over real line shapes.

## The renderer's restart checksum rolls each workload when a ConfigMap it mounts changes

The Loki Deployment mounts `loki-homelab-config` and `loki-homelab-rules`, and the checksum
skips the second. The Alloy DaemonSet mounts `loki-homelab-alloy-config` alone. So a `loki.yaml`
edit rolls Loki, and a `config.alloy` edit rolls Alloy. Alloy resumes from its positions file,
so its restart costs an ingestion pause, not lost lines.

## What the role persists, who reads it, and how Flux rolls it

- **A separate `ingressroute-push` router**
  (`k8s/roles/loki-homelab/builder.py:push_route`) is daniel-pi0's push-only door.
- **Persists:** `loki-homelab-data` (`longhorn-nobackup`, 10Gi) — logs, `744h` retention; treated
  as bulky and reconstructible in spirit, so the retention window is the real bound, not backup
  (`k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_storage_class`,
  `k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_size`,
  `k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_retention`).
- **The monitors that read from here:** the ruler's own rules and monitor-bridge's one
  LogQL check, `maintainerr`
  (`k8s/roles/monitor-bridge/files/checks/service.py:check_maintainerr`). A broken apply blinds
  the LogQL check without paging. The host crons'
  `status=` lines land here too, as the local record of each verdict.
- Flux applies this tag only after the traefik Kustomization is Ready
  (`scripts/renderer/template_filters/toposort.py:_entry_is_routed`). The Loki Deployment is
  `Recreate` (`k8s/roles/loki-homelab/builder.py:deployment`), so a change that rolls it takes log
  queries, pushes and the ruler down briefly.
- **Its rollout.** The renderer stamps the restart checksum on `loki-homelab` and `alloy`,
  because both read a ConfigMap of this render
  (`scripts/renderer/renderer_lib/restart.py:restart_values`). The Kustomization's
  `wait` holds both rollouts (`scripts/renderer/renderer_lib/bundle.py:tag_kustomization`).
  `k8s_autodeploy: false` (`k8s/roles/loki-homelab/defaults/main.yml:k8s_autodeploy`) gates no
  apply: Flux applies every merged change. It still stops Renovate automerging the image bump.
- **Flux prunes the cluster-scoped RBAC.** Flux prunes by its own inventory, which holds the Alloy ClusterRole and
  ClusterRoleBinding, so dropping one
  from `k8s/roles/loki-homelab/builder.py:alloy` deletes it live at the next
  promotion. Deleting the Kustomization deletes them too, because the tag takes the default
  deletion policy (`scripts/renderer/renderer_lib/bundle.py:flux_files`).

## The pipelines that drop, label or ship a stream are catalogued on a docs page

`k8s/roles/loki-homelab/docs/loki-homelab-pipelines.md` lists the access-log, Flux, CrowdSec, k3s and auditd
stages, with the measurement behind each.

## A departed pod's logs survive it — an empty result is usually the query

Loki keeps what a pod wrote after the pod is deleted, rescheduled or lost to a node reboot,
once Alloy has opened the pod's log file. The two exceptions are at the end of this section.

**HISTORY —** Measured 2026-09-10, a 2-day window on `{namespace="homelab"}` still answered for dozens of deleted
ReplicaSet generations. One of them, `speedtest-685455d6d9-fb847`, had been reported as holding nothing.

So an empty result for a pod that went away is a claim about the query, not about the pod,
until you have ruled out the query's window and its line budget, and the pod lived longer
than about 5 seconds. `probe.py loki-query --help`
(`scripts/diagnostics/probe_lib/metrics.py:LOKI_QUERY`) gives each default under
`--since` and `--limit`, and says how each one returns nothing for a
pod that did log.

Two cases are genuinely not durable, and both are narrower than "the pod's logs":

- **A pod deleted within about 5 seconds of starting leaves nothing.** Alloy's
  `discovery.kubernetes` publishes targets at most once every 5 seconds, a constant no config
  attribute changes, and `local.file_match` re-globs every 10. Kubelet removes the pod's log
  file when the pod is deleted. A file that appears and disappears between two publishes is
  never opened. A file Alloy has opened is read to its end, so the loss is the whole pod or
  nothing. A Job's or CronJob's pod is kept after it completes, so it is not at risk, but a
  pod its controller deletes on exit is. Airflow's task pods were the measured case, and
  `k8s/roles/airflow/builder.py:pod_template_configmap` makes each one linger past both
  intervals.
- **A line written just before a node goes down.** The container can write a line in the
  seconds between Alloy's last read and the node going down. Nothing here bounds that window,
  and no measurement in this repo has sized it.
