# observability — the cluster metrics plane plus the Claude Code telemetry stack (k3s)

This role holds Claude telemetry (the collector, Tempo and the Loki here) and the cluster's
metrics plane (Prometheus, kube-state-metrics and Grafana). Cluster LOGS are the exception:
`loki-homelab` holds those, separate by decision. Flux applies the role.

`builder.py` lists the files, and its parts under `builder_lib/` write them by plane:
`builder_lib/metrics.py`, `builder_lib/telemetry.py` and `builder_lib/grafana.py`, with the
shapes they share in `builder_lib/common.py`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=observability` gates the rollout
- **Images:** `otel/opentelemetry-collector-contrib` (`observability_k8s_collector_image`),
  `prom/prometheus` (`observability_k8s_prometheus_image`), `prom/alertmanager`
  (`observability_k8s_alertmanager_image`), `grafana/grafana`
  (`observability_k8s_grafana_image`), `registry.k8s.io/kube-state-metrics/kube-state-metrics`
  (`observability_k8s_kube_state_metrics_image`), `grafana/tempo`
  (`observability_k8s_tempo_image`), `grafana/loki` (`k8s_loki_image`)
- **Route:** `grafana.<domain>` · `grafana.local.<domain>`, Authelia one_factor
- **Claims:** `alertmanager-data` (no backup (StorageClass longhorn-nobackup)), `grafana-data`
  (no backup (StorageClass longhorn-nobackup)), `loki-data` (no backup (StorageClass
  longhorn-nobackup)), `prometheus-data` (no backup (StorageClass longhorn-nobackup)),
  `tempo-data` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

**`probe.py health observability` gates every workload in the role**, none of them named observability.

## A summary reads `<service or host>: <what is wrong>` and fits its cap once rendered

Quote or fold the YAML scalar. A templated summary needs a promtool case that asserts its render
(`tests/services/alert_rules/test_alert_runbook_urls.py::test_every_alert_summary_fits_the_cap_once_rendered_is_clean`).

## To change the notification text, edit homelab.tmpl and rewrite the renders

Then run `scripts/validate/alert_rules.py --write-renders` and review the rewritten `.txt`
files (`scripts/validate/notification_renders.py:render_problems`).

## The weekly reboot mutes every page but the Watchdog and a rule that carries `mute: "false"`, and the Pi has an earlier mute

Never write either mute interval as a literal; both derive from `estate/vars.yml`
(`tests/services/alertmanager/test_alertmanager_reboot_mute.py::test_moving_the_reboot_moves_the_mute`).
A critical on one event carries `mute: "false"`, and a new one joins
`tests/services/alertmanager/test_alertmanager_routing.py:THROUGH_THE_REBOOT`.

## One fault on every host is one message, so each grouping route nests the paging routes

An alert stops at the first route it matches
(`tests/services/alertmanager/test_alertmanager_grouping.py::test_a_host_plane_alert_groups_by_alertname_and_check_across_hosts`).

## A warning that fires for 48 hours pages as a critical; a rule opts out with `escalate: "false"`

An inhibit on a warning needs a copy in `templates/config/alertmanager.yml.j2`
(`tests/services/alertmanager/test_warning_escalation_exemptions.py`).
A warning from loki-homelab's ruler never reaches `ALERTS`, so it escalates only through a copy in
`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`
(`tests/services/alertmanager/test_log_warning_escalation.py`).

## A warning posts to Discord only if it fires for longer than 15 minutes, and never that it cleared

Make a rule that reports one event critical, or give it a window well over that wait
(`tests/services/alertmanager/test_alertmanager_grouping.py::test_a_warning_waits_fifteen_minutes_before_its_first_message`).
A new route for a non-critical alert takes the `discord-warnings` receiver
(`tests/services/alertmanager/test_alertmanager_routing.py::test_only_a_critical_posts_that_it_cleared`).

## A new host is one host-table entry: edit `files/rule-tables/`, run the generator, commit both

Run `scripts/dev/gen_host_rules.py`, never a hand edit of the rule files
(`scripts/dev/tests/repo_tools/test_gen_host_rules.py::test_the_committed_rule_files_are_the_render_of_their_tables_is_clean`).

## A new scrape job needs its owner in `homelab:scrape_job_service:info`

Add the job to one line of that rule in `files/rules/scrape-targets.yaml`; `ScrapeTargetDown` and
`ScrapeTargetFlapping` both read it (`tests/services/alert_rules/test_scrape_target_rule_jobs.py`).

## `HostCheckOverdue` is the backstop, and a new host check needs a `checks:` entry

The entry sits in the check's component, with its timer and an `about:` line, and `CheckFailed` and
`CheckNotReporting` then page the check. Give it a rule only for a hold, a label or a series those
two lack, and name that rule as `own_rule` (`hosts/tests/host_checks/test_expected_checks.py`)
(`tests/services/alertmanager/test_alertmanager_routing.py::test_a_unit_failure_its_hook_already_paged_reaches_only_the_blackhole`).

## An Alertmanager config edit stays in Jinja raw blocks, and a rule group ships only once named

A new file in `files/rules/` needs a promtool test in `tests/rules/` and an
`observability_rule_groups` entry.

## Start a missing-data arm in `hosts.yaml` from `up == 1`, so a dead exporter pages once

The arm then stays silent while the scrape fails, and `ScrapeTargetDown` pages alone with no
Alertmanager inhibit (`k8s/roles/observability/files/rule-tables/hosts.yaml`, table header).

## A new routed entry reloads Prometheus, because `blackbox-ingress` renders one target per entry

An entry opts out with `probe: false` (`tests/services/scraping/test_blackbox_ingress_targets.py`).

## A per-workload alert takes its `service` label from a recording rule, and Jobs run `restartPolicy: Never`

Its overrides live in `files/rules/workload-service.yaml`
(`tests/k8s/workloads/test_workload_service_overrides.py`).

## Prometheus keeps only the `claude_code_*` names from the collector, so a forged series fires no alert

A routed triage alert never reads one
(`hosts/tests/claude_code/test_claude_triage_alert_inputs.py::test_no_routed_alert_reads_a_series_a_session_can_send_is_clean`).

## Content logging is on, so Loki's retention is as sensitive as the transcripts

Keep the OTLP port bound to loopback
(`estate/vars.yml:observability_otlp_host_ip`).

`docs/monitoring/alerting/alert-plane-rules.md` holds each rule's full text.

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
`scripts/validate/grafana_dashboard_uids.py:DATASOURCES_TEMPLATES` declares. The two Postgres
datasources are not in `templates/config/grafana-datasources.yaml.j2`. `Warehouse` (uid
`warehouse`) is declared in `templates/config/grafana-warehouse-datasource.yaml.j2`, and
`Sports` (uid `sports`) in `templates/config/grafana-sports-datasource.yaml.j2`. Three tests and the
`validate-grafana-dashboards` prek hook enforce them. Read the dashboards page first.

**The dashboard ConfigMaps are a render.** `builder_lib/grafana.py:dashboards` renders one
per folder and passes each board through the `grafana_deploy_annotated` filter, which adds the
two deploy-annotation queries. The file joins the `observability` bundle, and Flux applies it
server-side, which the 262144-byte annotation cap on a client-side apply of the Infrastructure
folder needs. `tests/services/dashboards/test_dashboard_configmaps.py` renders the role and holds
every ConfigMap under the 1 MiB object cap.

**Flux applies every key of a dashboard ConfigMap.** A board dropped from
`observability_dashboard_folders` leaves the ConfigMap at the next Flux apply, because Flux
applies the whole object.

## One config change, one restart

Each workload carries its own trigger. A
ConfigMap edit rolls its own pod, except where the reader re-reads the mount (below): the builder
hashes the ConfigMap body into that pod template
as `checksum/config` (`k8s/roles/observability/builder_lib/common.py:_checksum`). A Secret edit rolls
through the renderer's restart annotation, which hashes the Secrets a pod template
names without putting their bytes in the annotation. prometheus reads the
`prometheus-scrape-credentials` Secret, alertmanager reads `alertmanager-config`, and grafana
reads `grafana-admin` and one `grafana-<name>-datasource` for each name in
`k8s/roles/observability/builder_lib/grafana.py:POSTGRES_DATASOURCES`, mounted as a projected
volume source beside its provisioning ConfigMap. One Secret edit rolls its readers alone.
An Alertmanager config edit rolls Alertmanager alone.

**An initContainer writes Grafana's admin password.** `GF_SECURITY_ADMIN_PASSWORD` seeds only a
new database, so the `admin-password` initContainer in `k8s/roles/observability/builder_lib/grafana.py:grafana` runs `grafana cli
admin reset-admin-password` from the `grafana-admin` Secret before every Grafana start. A
rotated `grafana_admin_password` changes that Secret, the annotation rolls grafana,
and the initContainer writes the new password. grafana is `Recreate`, so no server holds the
SQLite file while the CLI runs. The renderer's restart annotation rolls grafana when the
Secret changes.

Three kinds of ConfigMap carry no hash. Prometheus mounts `prometheus-config` and
`prometheus-rules` as directories and runs with `--config.auto-reload`, so an edit to either
reloads in place and never rolls the `Recreate` pod
(`k8s/roles/observability/builder_lib/metrics.py:DECIDED: the config and the rules reload in place`).
Grafana's file provisioner re-reads the dashboard ConfigMaps from their mounts every 30
seconds, so a board edit rolls nothing either. The renderer's
restart annotation hashes the ConfigMaps a pod mounts, but it skips every name in
`scripts/renderer/renderer_lib/restart.py:RELOADED_IN_PLACE`. Without that list, a board edit
would restart the `Recreate` grafana pod, and a config or rule edit would restart Prometheus.
`scripts/renderer/tests/manifests/test_renderer_restart_fleet.py::test_a_board_rule_or_scrape_config_edit_moves_no_restart_value`
renders the role and holds both values still across such an edit.

**`observability-verify` proves a config edit loaded.** A config Prometheus refuses leaves the
pod Ready on the old one. The builder writes a digest of `prometheus.yml` into a relabel rule
that matches no metric, and the Job waits until the running config holds it and the last reload
succeeded, then fails the deploy
(`k8s/roles/observability/tests/test_observability_verify.py::test_a_config_that_never_loads_fails`).
A rule-file edit renames no Job, so `PrometheusRuleReloadFailed` alone reports a rule file that
does not load.

**Widen the hash when you add a `data:` key.** Every `_checksum` call but Grafana's hashes ONE
key's body, so a second key in the `loki-config` ConfigMap lands outside the hash and the
pod never rolls.
`tests/services/scraping/test_observability_config_rolls_one_workload.py` guards the three ways
this goes QUIET.

## A collector image bump is checked against the rendered config before it merges

The `validate-alert-rules` hook runs `otelcol-contrib validate`, at the tag of
`observability_k8s_collector_image`, on the rendered `otel-collector-config` ConfigMap's
`config.yaml` (`scripts/validate/alert_rules.py`). A key the new release refuses fails the PR,
not the DaemonSet.

The `observability-verify` Job reads the pin back from the live DaemonSet and fails without it.
It is `k8s/roles/observability/builder.py:verify`, which digests the collector's documents and
runs `files/observability_verify.py` with `get` on the `otel-collector` DaemonSet and no other
grant. `k8s/roles/observability/tests/test_observability_verify.py` renders it through the Job
census and fails it on the collector render with its `hostIP` removed.

## Loki, Prometheus and Tempo bind loopback hostPorts, and Tempo's 4317 skips the pin

Claude Code runs on the **host**, not in a container, and exports to `127.0.0.1:4317` — a
`hostPort` bound to loopback, so the collector never becomes LAN-reachable. Loki, Prometheus
and Tempo carry the same `hostIP` pin on 3100/9090/3200 for `otelq`, another host process.
Tempo's otlp-grpc 4317 skips the pin: two hostPorts on one number wedge a pod in `Pending`.

## Alertmanager has no UI route; Karma is the alert UI, and one GET-only read door stays

The `karma` role
(`k8s/roles/karma/`) lists, filters and silences alerts, and reaches Alertmanager
in-cluster. The *At a glance* block reads the entry's own route alone, so it does not show
the one route `alertmanager.local.<domain>` keeps.

- `builder_lib/metrics.py:alertmanager_read_route` is a GET-only read door with no Authelia.
  It admits `/api/v2/alerts` and `/api/v2/silences`, so `probe.py health` can name a silenced
  or inhibited gated alert and `probe.py monitors` can list active silences. It admits the LAN
  and the node addresses only, whatever `k8s_public_route` says.
  `tests/k8s/edge/test_host_read_doors.py` holds the door to `GET` and the two paths.

## The `observability-prepull` Kustomization pulls Grafana's image alone, before its `Recreate`

The dashboards serve through a 482 MB Docker Hub pull (`flux_prepull_timeout` in
`defaults/main.yml`). `flux_prepull_workloads` scopes the Job to Grafana alone.
Loki and Tempo pin no node, and their images and kube-state-metrics' carry no `sh` for the Job's
script. Grafana prefers `k8s_primary_node` so the Job has a node to copy. A
pod the scheduler sends elsewhere after the Job ran pays the cold pull.

The alert plane's catalogue, inhibit list and history are in `docs/monitoring/alerting/alert-plane-rules.md`.

## Prometheus, Alertmanager and kube-state-metrics are pinned to daniel-box, so a dead daniel-server pages

`K8sNodeNotReady` needs all three alive. The reason a preference is not enough is at
`k8s/roles/observability/builder_lib/metrics.py:DECIDED: Prometheus, Alertmanager and kube-state-metrics`
(`tests/k8s/rendered_properties/_edge_property_rows.py`, the
`alert-path-pinned-to-the-primary-node` row).

## Eviction tiers

DECIDED: observability tiers — Prometheus and Alertmanager are `homelab-critical`; the other
pod templates are `homelab-best-effort`. Prometheus earns tier 1 because tier-1
monitor-bridge reads it every cycle via `PROMETHEUS_URL`. Alertmanager earns it because it is
the paging path, which the operator accepted. The exporters stay tier 4 — a lost one surfaces loudly as `up == 0`.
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
every master commit.

## Grafana runs only the plugins its image carries

`GF_PLUGINS_PREINSTALL_DISABLED` stops Grafana downloading plugins at start, and the
`clear-plugins` initContainer empties `/var/lib/grafana/plugins` before every start, because a
copy there loads in place of the image's. A plugin installed in the UI therefore lasts until the
next restart. Before you add a data source type or a panel type, check that the pinned image
carries it: Grafana's log names each one it loads in a `Plugin registered` line.
`tests/services/dashboards/test_grafana_bundled_plugins.py` holds both settings.

## Grafana logs in through Authelia (OIDC), and the admin form stays on

Grafana is an OIDC client of the Authelia portal: client `grafana` in
`k8s/roles/authelia/templates/config/configuration.yml.j2`, `GF_AUTH_GENERIC_OAUTH_*` in `k8s/roles/observability/builder_lib/grafana.py:grafana`. `admins` maps to
Grafana Admin, everyone else to Viewer.

Three rules hold this together: `GF_SERVER_ROOT_URL` decides the one route that completes an
OIDC login, keeping the admin form on as the break-glass path; the Authelia client keeps its
`with_groups` claims policy, or an `admins` user logs in as Viewer behind a green health gate;
and the client secret is one credential in two SOPS keys, rotated together.
`tests/services/dashboards/test_grafana_authelia_oidc.py` holds both roles to the three settings
that are written twice. `docs/monitoring/observability/observability-dashboards.md` has each rule in full.

The working-out lives in `docs/monitoring/observability/observability-dashboards.md`.
