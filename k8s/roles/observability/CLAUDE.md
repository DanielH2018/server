# observability — the cluster metrics plane plus the Claude Code telemetry stack (k3s)

This role holds Claude telemetry (the collector, Tempo and the Loki here) and the cluster's
metrics plane (Prometheus, kube-state-metrics and Grafana). Cluster LOGS are the exception:
`loki-homelab` holds those, separate by decision. Flux applies the role.

`builder.py` lists the files, and its parts under `builder_lib/` write them by plane:
`builder_lib/metrics.py`, `builder_lib/telemetry.py` and `builder_lib/grafana.py`, with the
shapes they share in `builder_lib/common.py`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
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
A warning from loki-homelab's ruler never reaches `ALERTS`. `WarningUnresolved` raises it only
when its second arm names it, reading `homelab_log_alert`. Name one there only if it has no `for:`,
and do not write it a copy in `k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`
(`tests/services/alertmanager/test_log_warning_escalation.py`).

## A warning posts to Discord only if it fires for longer than 15 minutes, and never that it cleared

Make a rule that reports one event critical, or give it a window well over that wait
(`tests/services/alertmanager/test_alertmanager_grouping.py::test_a_warning_waits_fifteen_minutes_before_its_first_message`).
A new route for a non-critical alert takes the `discord-warnings` receiver
(`tests/services/alertmanager/test_alertmanager_routing.py::test_only_a_critical_posts_that_it_cleared`).

## A new host takes a host-table entry, then every rule the host check names

Add it to `observability_expected_hosts`. A rule that selects by scrape job then reaches it. A
rule that lists hosts needs an edit, and `validate-alert-rules` names each one
(`scripts/validate/tests/alerts/test_host_rules.py::test_a_new_host_that_no_rule_matcher_admits_is_flagged`).

## A new scrape job needs its owner in `homelab:scrape_job_service:info`

Add the job to one line of that rule in `files/rules/scrape-targets.yaml`; `ScrapeTargetDown` and
`ScrapeTargetFlapping` both read it (`tests/services/alert_rules/test_scrape_target_rule_jobs.py`).

## `HostCheckOverdue` is the backstop, and a new host check needs a `checks:` entry

The entry sits in the check's component, with its timer and an `about:` line, and `CheckFailed` and
`CheckNotReporting` then page the check. Give it a rule only for a hold, a label or a series those
two lack, and name that rule as `own_rule` (`hosts/tests/host_checks/test_expected_checks.py`)
(`tests/services/alertmanager/test_alertmanager_routing.py::test_the_jobs_that_page_from_their_own_hook_reach_only_the_blackhole`).

## An Alertmanager config edit stays in Jinja raw blocks, and a rule group ships only once named

A new file in `files/rules/` needs a promtool test in `tests/rules/` and an
`observability_rule_groups` entry.

## Start a missing-data arm in `hosts.yaml` from `up == 1`, so a dead exporter pages once

The arm then stays silent while the scrape fails, and `ScrapeTargetDown` pages alone with no
Alertmanager inhibit (`k8s/roles/observability/files/rules/hosts.yaml`, file header).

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

## Run `claude -p` on the quiet host before investigating its collector: an idle stack looks broken

The stack can run for days fully green — every pod Ready, zero export failures, a green
heartbeat — while carrying no real signal. **Run `claude -p` on the quiet host before
investigating its collector**, and read the logs before the metrics, not from counters alone.
`docs/monitoring/observability/observability-dashboards.md`, *Why an idle stack is
indistinguishable from a broken one*, has the behaviours behind it.

## Edit a dashboard in `files/dashboards/**/*.json`, and list a new board in `observability_dashboard_folders`

`files/dashboards/**/*.json` is the source of truth for every board. To change one, edit the JSON,
or edit it in the UI and round-trip with `scripts/grafana/export_grafana_dashboards.py`, then deploy
**observability**. A new board file needs its name under its folder in
`observability_dashboard_folders`, or it is provisioned nowhere behind a green deploy. The two
Postgres datasources are not in `grafana-datasources.yaml.j2`: `templates/config/` holds
`grafana-sports-datasource.yaml.j2` and `grafana-warehouse-datasource.yaml.j2` for them. Read the dashboards page first.

## One config change, one restart

Each workload carries its own trigger. A
ConfigMap edit rolls its own pod, except where the reader re-reads the mount (below): the builder
hashes the ConfigMap body into that pod template
as `checksum/config` (`k8s/roles/observability/builder_lib/common.py:_checksum`). A Secret edit rolls
its readers through the renderer's restart annotation.

Prometheus' config and rules and the dashboard ConfigMaps reload in place and roll nothing
(`k8s/roles/observability/builder_lib/metrics.py:DECIDED: the config and the rules reload in place`,
`scripts/renderer/renderer_lib/restart.py:RELOADED_IN_PLACE`). The `observability-verify` Job fails
the deploy when Prometheus refuses a config. A rule file that does not load shows only as
`PrometheusRuleReloadFailed`.

**Widen the hash when you add a `data:` key.** Every `_checksum` call but Grafana's hashes ONE
key's body, so a second key in the `loki-config` ConfigMap lands outside the hash and the
pod never rolls.
`tests/services/scraping/test_observability_config_rolls_one_workload.py` guards the three ways
this goes QUIET.

## Loki, Prometheus and Tempo bind loopback hostPorts, and Tempo's 4317 skips the pin

Claude Code and `otelq` run on the host, so keep every `hostIP` pin at `127.0.0.1`. Then the
collector and the three stores never become LAN-reachable
(`tests/k8s/rendered_properties/_port_property_rows.py`, the
`observability-host-ports-are-on-127-0-0-1` row). Tempo's otlp-grpc 4317 skips the pin, because two
hostPorts on one number wedge a pod in `Pending`.

## Alertmanager has no UI route; Karma is the alert UI, and one GET-only read door stays

The `karma` role (`k8s/roles/karma/`) lists, filters and silences alerts. The *At a glance* block
does not show the one route `alertmanager.local.<domain>` keeps.

- `builder_lib/metrics.py:alertmanager_read_route` is a GET-only read door with no Authelia.
  It admits `/api/v2/alerts` and `/api/v2/silences`, so `probe.py health` can name a silenced
  or inhibited gated alert and `probe.py monitors` can list active silences. It admits the LAN
  and the node addresses only, whatever `k8s_public_route` says.
  `tests/k8s/edge/test_host_read_doors.py` holds the door to `GET` and the two paths.

## The `observability-prepull` Kustomization pulls Grafana's image alone, before its `Recreate`

The dashboards serve through a 482 MB Docker Hub pull (`flux_prepull_timeout` in
`defaults/main.yml`). `flux_prepull_workloads` scopes the Job to Grafana alone.

`docs/monitoring/alerting/alert-plane-rules.md` says how an alert becomes a message, which inhibits
mute which alerts, and how a host check reports.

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

The `flux` scrape job reads the three Flux controllers, and kube-state-metrics exports
`gotk_resource_info` from `observability_ksm_flux_resource_state`. A kind added to that config needs
`list` and `watch` in the ClusterRole beside it
(`tests/services/scraping/test_ksm_flux_resource_state.py`). `docs/deploy/flux-deploy-plane.md` has
the labels.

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

Keep the Authelia client's `with_groups` claims policy, or an `admins` user logs in as Viewer behind
a green health gate (`tests/services/dashboards/test_grafana_authelia_oidc.py`).

The working-out lives in `docs/monitoring/observability/observability-dashboards.md`.
