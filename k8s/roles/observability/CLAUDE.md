# observability — the cluster metrics plane plus the Claude Code telemetry stack (k3s, daniel-box)

This role holds Claude telemetry (the collector, Tempo and the Loki here) and the cluster's
metrics plane (Prometheus, kube-state-metrics and Grafana). Cluster LOGS are the exception:
`loki-homelab` holds those, separate by decision KL1. Flux applies the role.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=observability` gates the rollout
- **Images:** `otel/opentelemetry-collector-contrib` (`observability_k8s_collector_image`),
  `grafana/loki` (`observability_k8s_loki_image`), `prom/prometheus`
  (`observability_k8s_prometheus_image`), `prom/alertmanager`
  (`observability_k8s_alertmanager_image`), `grafana/grafana`
  (`observability_k8s_grafana_image`), `registry.k8s.io/kube-state-metrics/kube-state-metrics`
  (`observability_k8s_kube_state_metrics_image`), `grafana/tempo`
  (`observability_k8s_tempo_image`)
- **Route:** `grafana.<domain>` · `grafana.local.<domain>`, Authelia one_factor
- **Claims:** `alertmanager-data` (no backup (StorageClass longhorn-nobackup)), `grafana-data`
  (no backup (StorageClass longhorn-nobackup)), `loki-data` (no backup (StorageClass
  longhorn-nobackup)), `prometheus-data` (no backup (StorageClass longhorn-nobackup)),
  `tempo-data` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

**`probe.py health observability` gates every workload in the role**, none of them named observability.

## A summary reads `<service or host>: <what is wrong>` and fits its cap once rendered

Quote or fold the YAML scalar, because a summary holds a `: `. A templated summary needs a
promtool case whose `exp_annotations` asserts its render
(`tests/services/alert_rules/test_alert_runbook_urls.py`).

## To change the notification text, edit homelab.tmpl and rewrite the renders

Edit `files/alertmanager/homelab.tmpl`, run
`uv run python scripts/validate/alert_rules.py --write-renders`, and review the rewritten
`.txt` files under `k8s/roles/observability/tests/alertmanager/`.

## The weekly reboot mutes every paging route, never the Watchdog, and the Pi has an earlier mute

Never write the `weekly-reboot` or `pi-kernel-upgrade` interval as a literal: both derive from
`estate/vars.yml`. A new paging route carries the mute.

## One fault on every host is one message, so each grouping route nests the paging routes

A new paging route nests inside each grouping route, because an alert stops at the first route
it matches.

## A warning that fires for 48 hours pages as a critical; a rule opts out with `escalate: "false"`

`WarningUnresolved` escalates a warning held for 48 hours. An inhibit whose target is a warning
needs a copy in `templates/alertmanager-secret.yaml.j2`, because Prometheus cannot see it.

## A new host is one host-table entry: edit `files/rule-tables/`, run the generator, commit both

Never hand-edit `files/rules/host-checks.yaml` or `hosts.yaml`. Edit the table entry, run
`scripts/dev/gen_host_rules.py`, and commit the table and the rule file together.

## A new scrape job needs a line in exactly one `ScrapeTargetDown` rule

Add the job to one rule in `files/rules/scrape-targets.yaml` and to its `ScrapeTargetFlapping`
twin.

## `HostCheckOverdue` is the host checks' catch-all deadman, never a replacement for a pair

A new host check still gets its own `Failed`/`NotReporting` pair. A check that writes a verdict
exits 0 on a DOWN, so its unit fails only when no verdict was written.

## An Alertmanager config edit stays in Jinja raw blocks, and a rule group ships only once named

Keep every Go template expression in a Jinja raw block. A new file in `files/rules/` needs a
promtool test in `tests/rules/` and an entry in `observability_rule_groups`.

## `hosts.yaml` carries no `ScrapeTargetDown` inhibit, by decision, so a dead exporter pages once

Do not add one: the `DECIDED:` marker in the table's header holds the reason.

## A new routed entry rolls Prometheus, because `blackbox-ingress` renders one target per entry

An entry opts out of the probe with `probe: false`.

## A per-workload alert takes its `service` label from a recording rule, and Jobs run `restartPolicy: Never`

Read `service` from `files/rules/workload-service.yaml`, and keep every rendered Job on
`restartPolicy: Never`.

## Prometheus keeps only the `claude_code_*` names from the collector, so a forged series fires no alert

A routed triage alert never reads a series a fenced session can send.

## Content logging is on, so Loki's retention is as sensitive as the transcripts

Keep the OTLP port bound to loopback
(`k8s/roles/observability/defaults/main.yml:observability_otlp_host_ip`).

`docs/monitoring/alerting/alert-plane-rules.md` holds the full text of each alert-plane rule
above, with its tests, its catalogue and its history.

## Run `claude -p` on the quiet host before investigating its collector: an idle stack looks broken

The stack can run for days fully green — every pod Ready, zero export failures, a green
heartbeat — while carrying no real signal. **Run `claude -p` on the quiet host before
investigating its collector**, and read the logs before the metrics, not from counters alone.
The four behaviours behind it are on the docs page.
`claude-otel-health` checks OTLP reachability, and the `OtelCollectorExportFailing` rule
arms export failures — neither can detect "nobody is using it". The heartbeat is a daniel-box
timer that its host package ships (`hosts/components/claude-code/`), not this role. `TempoBlocklistPollFailing`
pages when Tempo's blocklist poll fails: stored traces go unsearchable behind a Ready pod.

## Edit a dashboard in `files/dashboards/**/*.json`, and list a new board in `observability_dashboard_folders`

`files/dashboards/**/*.json` is the source of truth for every board, in the folders and board
lists `observability_dashboard_folders` holds. To change one: edit the JSON, or edit it in the
UI and round-trip with `scripts/grafana/export_grafana_dashboards.py`, then deploy
**observability**. A new board file also needs its name under its folder in that map. Three
editing rules each otherwise leave a green deploy behind a blank board: a board in an unlisted
folder is provisioned nowhere; a hand-edited board must stay in the writers' form; every
datasource ref must resolve to a uid that a template in
`scripts/validate/grafana_dashboard_uids.py:DATASOURCES_TEMPLATES` declares. The `Warehouse`
datasource (uid `warehouse`) is declared in `templates/grafana-warehouse-datasource-secret.yaml.j2`,
not in `templates/grafana.yaml.j2`. Three tests and the
`validate-grafana-dashboards` prek hook enforce them. Read the dashboards page first.

**The dashboard ConfigMaps are a render.** `templates/grafana-dashboards.yaml.j2` renders one
per folder and passes each board through the `grafana_deploy_annotated` filter, which adds the
two deploy-annotation queries. The file joins the `observability` bundle, and Flux applies it
server-side, which the 262144-byte annotation cap on a client-side apply of the Infrastructure
folder needs. `tests/services/dashboards/test_dashboard_configmaps.py` renders the bundle and holds
every ConfigMap under the 1 MiB object cap.

**Flux applies every key of a dashboard ConfigMap.** A board dropped from
`observability_dashboard_folders` leaves the ConfigMap at the next Flux apply, because Flux
applies the whole object.

## One config change, one restart

This role sets `manifests_rollout: ''`, and each workload carries its own trigger (#2858). A
ConfigMap edit rolls its own pod: the template hashes the ConfigMap body into that pod template
as `checksum/config` (`k8s/templates/checksum-annotation.yml.j2`). A Secret edit rolls
through the renderer's restart annotation, which hashes the Secrets a pod template
names without putting their bytes in the annotation. The role's defaults list its workloads as
`manifests_self_rollouts`, from
`k8s/roles/observability/defaults/main.yml:observability_stabilise_workloads`. Each
Secret reader names the rendered files its pod reads in `restart_secrets`:
`secret-prometheus-scrape-credentials.yaml` for prometheus, `secret-grafana-admin.yaml` and
`grafana-warehouse-datasource-secret.yaml` for grafana, and `alertmanager-secret.yaml` for
alertmanager. The first two render from the role's `render_secrets` entries. Grafana mounts
the warehouse datasource Secret as a projected volume source, beside its provisioning
ConfigMap.
`tests/services/scraping/test_observability_config_rolls_one_workload.py` holds that
declaration equal to the Secrets each pod reads. One Secret edit then rolls its readers alone.
An Alertmanager config edit rolls Alertmanager alone.

**An initContainer writes Grafana's admin password.** `GF_SECURITY_ADMIN_PASSWORD` seeds only a
new database, so the `admin-password` initContainer in `grafana.yaml.j2` runs `grafana cli
admin reset-admin-password` from the `grafana-admin` Secret before every Grafana start. A
rotated `grafana_admin_password` changes `secret-grafana-admin.yaml`, the annotation rolls grafana,
and the initContainer writes the new password. grafana is `Recreate`, so no server holds the
SQLite file while the CLI runs. The renderer's restart annotation rolls grafana when the
Secret changes.

Two kinds of ConfigMap carry no hash. Prometheus mounts `prometheus-rules`
as a directory and runs with `--config.auto-reload`, so a rule edit reloads in place and never
rolls the `Recreate` pod
(`k8s/roles/observability/templates/prometheus.yaml.j2:DECIDED: rules reload in place`).
Grafana's file provisioner re-reads the dashboard ConfigMaps from their mounts every 30
seconds, so a board edit rolls nothing either. Both hold after the flip too. The renderer's
restart annotation hashes the ConfigMaps a pod mounts, but it skips every name in
`scripts/renderer/renderer_lib/restart.py:RELOADED_IN_PLACE`. Without that list, a board edit
would restart the `Recreate` grafana pod once the dashboards join the bundle, and a rule edit
would restart Prometheus.
`scripts/renderer/tests/manifests/test_renderer_self_rollout_restart.py::test_a_board_or_rule_edit_after_the_flip_moves_no_restart_value`
renders the flipped role and holds both values still across such an edit.

Every entry declares `restart_on: []`, which the renderer ignores for a self-rollout entry.

**Widen the capture when you add a `data:` key.** Every capture but Grafana's holds ONE key's
body, so a second key in `prometheus.yaml.j2` lands outside the hash and the pod never rolls.
`tests/services/scraping/test_observability_config_rolls_one_workload.py` guards the three ways
this goes QUIET.

## A collector image bump is checked against the rendered config before it merges

The `validate-alert-rules` hook runs `otelcol-contrib validate`, at the tag of
`observability_k8s_collector_image`, on the rendered `otel-collector-config` ConfigMap's
`config.yaml` (`scripts/validate/alert_rules.py`). A key the new release refuses fails the PR,
not the DaemonSet.

The `observability-verify` Job reads the pin back from the live DaemonSet and fails without it.
It lives in `templates/verify/` and runs `files/observability_verify.py` with `get` on the
`otel-collector` DaemonSet and no other grant.
`k8s/roles/observability/tests/test_observability_verify.py` renders it through the
Job census and fails it on the collector render with its `hostIP` removed.

## Loki, Prometheus and Tempo bind loopback hostPorts, and Tempo's 4317 skips the pin

Claude Code runs on the **host**, not in a container, and exports to `127.0.0.1:4317` — a
`hostPort` bound to loopback, so the collector never becomes LAN-reachable. Loki, Prometheus
and Tempo carry the same `hostIP` pin on 3100/9090/3200 for `otelq`, another host process.
Tempo's otlp-grpc 4317 skips the pin: two hostPorts on one number wedge a pod in `Pending`.

## Alertmanager has no UI route; Karma is the alert UI, and one GET-only read door stays

The `karma` role
(`k8s/roles/karma/`) lists, filters and silences alerts, and reaches Alertmanager
in-cluster. The *At a glance* block reads `ingressroute.yaml.j2` alone, so it does not show
the one route `alertmanager.local.<domain>` keeps.

- `templates/alertmanager-read-ingressroute.yaml.j2` is a GET-only read door with no Authelia.
  It admits `/api/v2/alerts` and `/api/v2/silences`, so `probe.py health` can name a silenced
  or inhibited gated alert and `probe.py monitors` can list active silences. It admits the LAN
  and the node addresses only, whatever `k8s_public_route` says.
  `tests/k8s/edge/test_alertmanager_read_route.py` holds the door to `GET` and the two paths.

## The `observability-prepull` Kustomization pulls Grafana's image alone, before its `Recreate`

The dashboards serve through a 482 MB Docker Hub pull (`flux_prepull_timeout` in
`defaults/main.yml`, #5867). `flux_prepull_workloads` scopes the Job to Grafana alone (#5875).
The other Deployments pin no node, and the Loki, Tempo and kube-state-metrics images carry no
`sh` for the Job's script. Grafana prefers `k8s_primary_node` so the Job has a node to copy. A
pod the scheduler sends elsewhere after the Job ran pays the cold pull.

The alert plane's catalogue, inhibit list and cutover history are in `docs/monitoring/alerting/alert-plane-rules.md`.

## Eviction tiers

DECIDED: observability tiers — Prometheus and Alertmanager are `homelab-critical`; the other
pod templates are `homelab-best-effort` (#1851). Prometheus earns tier 1 because tier-1
monitor-bridge reads it every cycle via `PROMETHEUS_URL`. Alertmanager earns it because it is
the paging path, which the operator accepted on 2026-10-12 (#4693, the M1 plan's open question
1). The exporters stay tier 4 — a lost one surfaces loudly as `up == 0`.
`tests/k8s/workloads/test_pod_template_hygiene.py` holds every long-running pod template to one
of the four classes.

## Flux in the metrics plane

The `flux` scrape job reads the three Flux controllers' `http-prom` port and drops every
`_bucket` series. kube-state-metrics exports `gotk_resource_info` for Kustomizations and
OCIRepositories from the config in
`k8s/roles/observability/defaults/main.yml:observability_ksm_flux_resource_state`.
That config travels as the `--custom-resource-state-config` argument, not a ConfigMap, so a
change to it rolls kube-state-metrics through the apply and adds no key for the rolls-one-workload
guard to track. A kind added to the config needs `list` and `watch` in the ClusterRole beside it;
`tests/services/scraping/test_ksm_flux_resource_state.py` fails a kind with no grant.
`docs/deploy/flux-deploy-plane.md` has the labels, and why `suspended` is absent rather than `"false"`.
A Kustomization's `content_digest` label is the tag's own rendered-content digest. It is what
`probe.py health` matches a flux-owned tag's reference time on, because `revision` moves on
every master commit (#5338).

## Grafana logs in through Authelia (OIDC), and the admin form stays on

Grafana is an OIDC client of the Authelia portal: client `grafana` in
`config-secret.yaml.j2`, `GF_AUTH_GENERIC_OAUTH_*` in `grafana.yaml.j2`. `admins` maps to
Grafana Admin, everyone else to Viewer.

Three rules hold this together: `GF_SERVER_ROOT_URL` decides the one route that completes an
OIDC login, keeping the admin form on as the break-glass path; the Authelia client keeps its
`with_groups` claims policy, or an `admins` user logs in as Viewer behind a green health gate;
and the client secret is one credential in two SOPS keys, rotated together.
`tests/services/dashboards/test_grafana_authelia_oidc.py` holds both roles to the three settings
that are written twice. `docs/monitoring/observability/observability-dashboards.md` has each rule in full.

The working-out lives in `docs/monitoring/observability/observability-dashboards.md`.
