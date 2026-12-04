# observability — the cluster metrics plane plus the Claude Code telemetry stack (k3s, daniel-box)

The workloads in the `observability` namespace all belong to this role. Claude telemetry
is the collector, Tempo and the Loki here. The cluster's metrics plane is Prometheus — what
monitor-bridge reads through `PROMETHEUS_URL` — plus kube-state-metrics and Grafana. Cluster
LOGS are the exception: `loki-homelab` holds those, separate by decision KL1.

Claude Code runs on the **host**, not in a container, and exports to `127.0.0.1:4317` — a
`hostPort` bound to loopback, so the collector never becomes LAN-reachable. Loki, Prometheus
and Tempo carry the same `hostIP` pin on 3100/9090/3200 for `otelq`, another host process.
Tempo's otlp-grpc 4317 skips the pin: two hostPorts on one number wedge a pod in `Pending`.

**Prometheus keeps only the `claude_code_*` names from the collector.** The fenced triage and
Renovate sessions export here, and they read untrusted text. A metric they forged under any
other name could fire a routed triage alert
(`hosts/tests/claude_code/test_claude_triage_alert_inputs.py::test_no_routed_alert_reads_a_series_a_session_can_send_is_clean`).

Flux applies the role (its entry is in `k8s/services.yml`).

**A collector image bump is checked against the rendered config before it merges.** The
`validate-alert-rules` hook runs `otelcol-contrib validate`, at the tag of
`observability_k8s_collector_image`, on the rendered `otel-collector-config` ConfigMap's
`config.yaml` (`scripts/validate/alert_rules.py`). A key the new release refuses fails the PR,
not the DaemonSet.

The `observability-verify` Job reads the pin back from the live DaemonSet and fails without it.
It lives in `templates/verify/` and runs `files/observability_verify.py` with `get` on the
`otel-collector` DaemonSet and no other grant.
`k8s/roles/observability/tests/test_observability_verify.py` renders it through the
Job census and fails it on the collector render with its `hostIP` removed.

The working-out lives in `docs/monitoring/observability/observability-dashboards.md`.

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

**Alertmanager has no UI route; Karma is the alert UI.** The `karma` role
(`k8s/roles/karma/`) lists, filters and silences alerts, and reaches Alertmanager
in-cluster. The *At a glance* block reads `ingressroute.yaml.j2` alone, so it does not show
the one route `alertmanager.local.<domain>` keeps.

- `templates/alertmanager-read-ingressroute.yaml.j2` is a GET-only read door with no Authelia.
  It admits `/api/v2/alerts` and `/api/v2/silences`, so `probe.py health` can name a silenced
  or inhibited gated alert and `probe.py monitors` can list active silences. It admits the LAN
  and the node addresses only, whatever `k8s_public_route` says.
  `tests/k8s/edge/test_alertmanager_read_route.py` holds the door to `GET` and the two paths.

**The `observability-prepull` Kustomization pulls Grafana's image before its `Recreate`**, so the
dashboards serve through a 482 MB Docker Hub pull (`flux_prepull_timeout` in
`defaults/main.yml`, #5867). `flux_prepull_workloads` scopes the Job to Grafana alone (#5875).
The other Deployments pin no node, and the Loki, Tempo and kube-state-metrics images carry no
`sh` for the Job's script. Grafana prefers `k8s_primary_node` so the Job has a node to copy. A
pod the scheduler sends elsewhere after the Job ran pays the cold pull.

## Eviction tiers

DECIDED: observability tiers — Prometheus and Alertmanager are `homelab-critical`; the other
pod templates are `homelab-best-effort` (#1851). Prometheus earns tier 1 because tier-1
monitor-bridge reads it every cycle via `PROMETHEUS_URL`. Alertmanager earns it because it is
the paging path, which the operator accepted on 2026-10-12 (#4693, the M1 plan's open question
1). The exporters stay tier 4 — a lost one surfaces loudly as `up == 0`.
`tests/k8s/workloads/test_pod_template_hygiene.py` holds every long-running pod template to one
of the four classes.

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

## Alert plane

kube-state-metrics collects ConfigMaps for one annotation, `homelab/check-verdict`, and CronJobs
for their last successful time. The pi-peer-backup CronJob writes the annotation (M6 B7), and
the `pods` rule group reads it beside the autofix-bridge exporter and
the cloudflare-ddns Deployments' availability. The Prometheus job drops
every other ConfigMap and CronJob family. The ClusterRole's ConfigMap `list` grant cannot be
narrowed by name, and no collector exports ConfigMap `data`. The `pod-producers` group judges
configarr's sync Jobs from `kube_job_status_*`, selecting them by name, because
kube-state-metrics exports no Job labels.

Prometheus sends alerts to the role's Alertmanager and scrapes it as job `alertmanager`, which
carries no `origin` label, and `ScrapeTargetDown` pages a failed scrape.
An Alertmanager that crash-loops on `invalid state` after a Longhorn fault has a corrupt
`nflog` or `silences` file, and `docs/monitoring/alerting/healthchecks-io-deadman.md`, *When Alertmanager fails to
start*, has the recovery.
Its config, credentials included, is the `alertmanager-config` Secret, and every Go template
expression in it sits in a Jinja raw block. Each rule group is a plain-YAML file in
`files/rules/` with a promtool test in `tests/rules/`, and ships only once
`observability_rule_groups` names it. The routing tree, the receivers and the rule conventions
are in `docs/archive/monitoring/m1-alertmanager.md`.

**A summary reads `<service or host>: <what is wrong>`.** The subject is the rule's own
`service` label, an inventory host, or labels of the firing series, and
`tests/services/alert_rules/test_alert_runbook_urls.py::test_every_alert_summary_opens_with_its_service_or_host_is_clean`
fails any other shape. A summary holds a `: `, so its YAML scalar is quoted or folded.
A summary fits `SUMMARY_CAP` as rendered, and
`tests/services/alert_rules/test_alert_runbook_urls.py::test_every_alert_summary_fits_the_cap_once_rendered_is_clean`
measures the `summary` a promtool test's `exp_annotations` holds, so a templated summary's
render needs a test case that asserts it.

**The notification text is pinned by its renders.** `files/alertmanager/homelab.tmpl` writes
the Discord and email bodies, and `k8s/roles/observability/tests/alertmanager/` holds
six alert groups with the text each body must render for them.
`scripts/validate/notification_renders.py:render_problems` fails any difference. To change the
text, edit the template, run `uv run python scripts/validate/alert_rules.py --write-renders`,
and review the rewritten `.txt` files.

**One fault on every host is one message.** Alertmanager groups by `alertname` and `service`,
and a host-plane rule's `service` is its host. The route for a `service` that names an
inventory host groups by `alertname` alone, and the title lists the hosts the group carries.
The route for `WarningUnresolved` groups by `escalated_from`, so one message names the warning
it escalates and lists the services. Each grouping route nests the paging routes, because an
alert stops at the first route it matches.
`tests/services/alertmanager/test_alertmanager_grouping.py::test_a_host_plane_alert_groups_by_alertname_alone`
walks the tree with inheritance.

**The weekly reboot mutes every paging route, never the Watchdog.** The `weekly-reboot` time
interval derives from the reboot cron's `weekly_reboot_*` values and the mute's lead and
recovery allowance in `estate/vars.yml`. A schedule written here as a literal would stop
following the reboot.
`tests/services/alertmanager/test_alertmanager_reboot_mute.py::test_moving_the_reboot_moves_the_mute`
holds the interval to that sum, and
`tests/services/alertmanager/test_alertmanager_routing.py::test_every_route_a_paging_alert_reaches_is_muted`
walks the routing tree to prove the alerts reach the mute.

**daniel-pi's alerts are also muted from its kernel install to the reboot.** The Pi installs
kernel packages `pi_kernel_upgrade_lead_minutes` before the reboot's cron, and the install
saturates its SD card. The `pi-kernel-upgrade` interval runs from that start to the opening
of `weekly-reboot`, and only the `service="daniel-pi"` route carries it. The Pi's timer and the
interval read the one variable in `estate/vars.yml`.
`tests/services/alertmanager/test_alertmanager_reboot_mute.py::test_the_pi_kernel_install_starts_when_its_mute_opens`
holds the two together.

**A warning that fires for 48 hours pages as a critical.** `WarningUnresolved` in
`files/rules/alerting-meta.yaml` reads firing warnings from `ALERTS` and escalates each one
that holds for 48 hours, so it reaches Discord and email instead of repeating in Discord
alone (#8218). It moves the source's name and service to `escalated_from` and
`escalated_service`, and carries `service="alert-escalation"`, a tag no health gate reads.
To silence one escalation, match `escalated_from`. Every firing notification ends with a Karma
link, which `homelab.tmpl` filters to the escalated warning here, because `ALERTS` carries no
annotations to copy the runbook from. Shadow
and drill alerts never escalate, and neither does a rule labelled `escalate: "false"`:
`DeployHoldActive`, `FluxSuspended`, and the weekly scans' `AideCheckFailed` and
`RkhunterScanFailed`, which hold until someone reviews the scan by hand. Such a warning repeats
daily instead of every 6h.
`tests/services/alertmanager/test_warning_escalation_exemptions.py` holds that exempt set to the
rules. The rule has no `for:`, because a Prometheus restart resets every alert's activation
(`docs/archive/monitoring/m6-retire-kuma.md`, Open question 9). It counts the
stored `ALERTS` samples of the last 48 hours against the Watchdog's instead, so a gap of
about 2 hours does not restart the age. Prometheus cannot see an inhibit, so each inhibit
whose target is a warning has a copy in `templates/alertmanager-secret.yaml.j2` that holds
the escalation, and the same test module fails an inhibit with no copy.

**The host-plane rule groups render from tables, so a new host is one host-table entry.**
`scripts/dev/gen_host_rules.py` writes `files/rules/host-checks.yaml` and `files/rules/hosts.yaml`
from `files/rule-tables/`. Each rule there names its hosts with a selector: every host, a
list, a scrape job, a host-package component or a host_vars key. The generator renders one
copy per host, and each copy names its host as a literal `service`, because a node has no
workload-service join. The host table is
`k8s/roles/observability/defaults/main.yml:observability_expected_hosts`, which gives each host
its scrape job and its `HostUpdateStale` limit. To change a host-plane rule, edit its table
entry, run the generator, and commit the table and the rule file together. The
`gen-host-rules` prek hook and
`scripts/dev/tests/repo_tools/test_gen_host_rules.py::test_the_committed_rule_files_are_the_render_of_their_tables_is_clean`
fail a rule file that differs from its table. The generator refuses to render while an
inventory host has no host-table entry, so every host pages for its reconcile and its updates. `docs/deploy/host-packages.md` is the
runbook for both pages. `WiredLinkDown` takes one copy per node whose host_vars set
`k3s_node_static_link`, reading that link's carrier and operstate (#5124).
`WiredGatewayUnreachable` takes the same nodes and reads the `wired-gateway` check, which pings
the gateway bound to that link, so a link that keeps carrier with no working path still pages.

**`HostCheckOverdue` is the host checks' catch-all deadman, never a replacement for a pair.**
One rule per host compares each check's timestamp with the
`homelab_check_deadline_seconds` the check declares, so a new producer is covered before
its own `Failed`/`NotReporting` pair exists (#6166). It cannot see a file that is gone,
because only a check's name says which series should exist, and it fires beside every
pair's stale arm. An Alertmanager inhibit keyed on `check` and `origin` mutes it wherever a
`*NotReporting` pair fires, shadow or not, so it pages alone only for a producer with no
pair (#6186). `SystemdUnitsFailed` covers the other gap, a unit that fails with no hook or
verdict of its own: host-maintenance's `systemd-units` check counts every failed system unit
on each host every 5 minutes (#8219). It fires once per failed unit. A unit whose
`OnFailure=` Discord hook had paged when the check first found it failed carries
`paged_by="homelab-alert"` until it recovers. The hook is a `homelab-alert@` instance or the
unit's own `homelab-<name>-alert.service`, and a page that the hook's rate limit skipped
counts as paged. The label never changes
mid-failure, because a changed label set would resolve the firing alert. A blackhole route in `templates/alertmanager-secret.yaml.j2`
takes that label, so the unit pages once, and `WarningUnresolved` drops the label so its
escalation still pages
(`tests/services/alertmanager/test_alertmanager_routing.py::test_a_unit_failure_its_hook_already_paged_reaches_only_the_blackhole`).
The triage poll's hook-paged `SystemdUnitsFailed` also inhibits `ClaudeTriagePollNotReporting`
on the same `origin`, and that rule's `for: 7m` lets the source fire first at every phase of the
5-minute check, so a poll that fails every tick pages once (`tests/services/alertmanager/test_alertmanager_triage_poll_inhibit.py`). A
pair with a `for:` is pending when `HostCheckOverdue` would fire, so `HostCheckOverdue` skips
a check whose pair is pending, and fires 2 minutes after the pair, held by it.
A check that writes a
verdict exits 0 on a DOWN, as the weekly scans and `systemd-units` itself do, so its unit fails
only when no verdict was written and the verdict never pages twice. The per-check literals and their pin tests stay, for the
reason `docs/archive/monitoring/m3-textfile-timer.md` gives under the deadline
series. `HostRebootOverdue` pages a reboot-class change that has waited 8 days. It ages the
change from `homelab_host_reboot_pending_since_seconds`, which a later package change never
moves. `homelab-reconcile-metrics.service` rewrites the reconcile file at boot, so a
`homelab_host_reboot_pending 1` does not outlive the reboot that cleared it (#6188). The rule's
15-minute `for` covers the scrapes between the boot and that unit.

**`ScrapeTargetDown` is one rule per owning role, and a new scrape job needs a line in one.**
`files/rules/scrape-targets.yaml` gives each rule a literal `service`, because a static scrape
job has no other source for it. The last rule catches a job that none of the others names, with
`service="unmapped"`. `tests/services/alert_rules/test_scrape_target_rule_jobs.py` fails until every
rendered job is in exactly one named rule. Each rule has a `ScrapeTargetFlapping` twin with
the same job matcher and `service`. It pages a target that failed more than 30% of its scrapes
over 30 minutes and went down at least twice, with no 11-minute window of the 30 failing every
scrape. That is the flapping case the per-series 10-minute hold
never fires on (#6626). `tests/services/alert_rules/test_scrape_target_flap_rule.py` holds the two
sets equal. These rules and `files/rules/log-pipeline.yaml` page since M6's batch A3
Cutover-b. `BlackboxExporterDown` holds back
`ScrapeTargetDown` for job `blackbox-ingress` through an Alertmanager inhibit, so a dead exporter
pages once (`tests/services/alertmanager/test_alertmanager_blackbox_inhibit.py`).
`FluxControllerDown`'s `up == 0` arm holds back `ScrapeTargetDown` for the same `job` and
`instance`, so a dead Flux controller pages once, as a critical
(`tests/services/alertmanager/test_alertmanager_flux_inhibit.py`).
`PiHostDown` holds back `PiPortDead`, so a dead Pi pages as the host and not once per published
port (`tests/services/alertmanager/test_alertmanager_pi_inhibit.py`). The inhibit has no `equal` list,
because the two alerts share no `instance`, and the estate has one Pi.
The two k3s-cron rule pairs in `files/rules/host-checks.yaml` page since M6's batch B1
Cutover-1b.
`files/rules/initial-setup-checks.yaml`, `other-setup-checks.yaml` and `pod-producers.yaml` hold
the rules of M6 batches B2, B4 and B6b, and they page since the
combined Cutover-1b. `EtcdRestoreDrillFailed` is critical, so a failed monthly drill pages Discord
and email until a drill run passes.
`files/rules/extra-probes.yaml` holds the rules for the 14 hand-written probes
and the Pi's port arm. Its per-target alerts take `service` from the `blackbox-extra` and
`blackbox-pi-ports` scrape jobs, so their rule labels carry none, and they page since M6's batch B8
Cutover-b.
`files/rules/pods.yaml` holds the rules for autofix-bridge, the two
cloudflare-ddns Deployments and the pi-peer-backup CronJob, and they page since M6's batch B7
Cutover-1b. An inhibit in `alertmanager-secret.yaml.j2` lets `AutofixBridgeDown` hold the
`ScrapeTargetDown` rule for the same job, so one dead exporter pages once.
M6's temporary no-pager guard rule, which paged a tile that was gone while its replacement rule was
still shadow, left with B9's Cutover-1b, the last batch to hold a term in it.

**`files/rules/hosts.yaml` holds the host rules, one copy per host.** Its disk, memory,
temperature and UPS rules replace monitor-bridge's `disk`, `memory`, `host_temp` and `ups`
checks and page since M6's batch A1 Cutover-b. Its Pi pressure rules replace the Prometheus half
of `pi_pressure` and page since B8's. `HostClockUnsynchronised` ports no bridge check: it pages
a host whose kernel reports its clock unsynchronised, or more than 0.5s off, for 15 minutes
(#8518). The generator renders each host its own copy, as for `host-checks`. A1 has no
Alertmanager inhibit on
`ScrapeTargetDown`, by the `DECIDED:` marker in its table's header. A missing-data arm starts from
`up == 1`, so it fires only while the scrape succeeds and the series is absent. A dead exporter
pages once, through `ScrapeTargetDown`. The two coverage-floor rules count hosts, so they carry
neither `job` nor `instance`, and a dead exporter also pages through them.

**The `blackbox-ingress` job probes every ingress tile through blackbox-exporter.** It is
hand-written in `prometheus.yaml.j2` and renders one target per entry the
`ingress_probe_targets` filter yields. These probes are the only ones on the ingress names. An entry opts out with `probe: false`. Each
target sets `service`, `module` and `page_tier`, and the `ingress-probes` rules take `service`
from the target rather than from a literal. A new routed entry therefore changes
`prometheus.yml` and rolls Prometheus. `tests/services/scraping/test_blackbox_ingress_targets.py`
pins the targets to the filter's output, and
`docs/archive/monitoring/m4-blackbox-ingress.md` has the design.

**A per-workload alert takes its `service` label from a recording rule.**
`k8s/roles/observability/files/rules/workload-service.yaml` records one series per
Deployment, DaemonSet and pod, each carrying the deploy tag as `service`. kube-state-metrics
exports the `homelab/role` and `kustomize.toolkit.fluxcd.io/name` labels through its
`--metric-labels-allowlist`. It collects ReplicaSets only for `kube_replicaset_owner`, the hop
from a pod to its Deployment, and the `kube-state-metrics` scrape job drops the other
`kube_replicaset_*` families. It collects Jobs for `homelab:gate_job_duration_seconds`, the
duration of each soak, snapshot and verify Job a landing waits on (#5675), and the scrape job
keeps five `kube_job_*` families of the seventeen. A workload with no label resolves through a literal override
table in the rule, then to `k3s` in the add-on namespaces, then to `unmapped`.
`tests/k8s/workloads/test_workload_service_overrides.py` derives the table from the render. The
pod mapping leaves out Job-owned and ownerless pods outside the add-on namespaces. That holds
only while every rendered Job runs under `restartPolicy: Never`, which the
`job-restart-policy-is-never` row of `tests/k8s/rendered_properties/test_rendered_properties.py` enforces.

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

## Dashboards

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

## The trap: an idle stack is indistinguishable from a broken one

The stack can run for days fully green — every pod Ready, zero export failures, a green
heartbeat — while carrying no real signal. **Run `claude -p` on the quiet host before
investigating its collector**, and read the logs before the metrics, not from counters alone.
The four behaviours behind it are on the docs page.
`claude-otel-health` checks OTLP reachability, and the `OtelCollectorExportFailing` rule
arms export failures — neither can detect "nobody is using it". The heartbeat is a daniel-box
timer that its host package ships (`hosts/components/claude-code/`), not this role. `TempoBlocklistPollFailing`
pages when Tempo's blocklist poll fails: stored traces go unsearchable behind a Ready pod.

## Content logging is on

`OTEL_LOG_USER_PROMPTS`, `OTEL_LOG_ASSISTANT_RESPONSES`, `OTEL_LOG_TOOL_DETAILS` and
`OTEL_LOG_TOOL_CONTENT` are all `1`, so prompts, responses and tool output land in Loki
**verbatim**. That is why the OTLP port is bound to loopback
(`k8s/roles/observability/defaults/main.yml:observability_otlp_host_ip`). Treat Loki's retention window as
sensitive as the transcripts themselves.
