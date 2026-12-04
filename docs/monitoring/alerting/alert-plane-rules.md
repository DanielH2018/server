# Alert plane rule catalogue

This page holds the catalogue and the cutover history behind the alert-plane rules in
`k8s/roles/observability/CLAUDE.md`. That file keeps the rules a session follows when it edits
the alert plane. This page lists which rule file holds which alerts, which inhibits mute which
alerts, and which M6 batch moved each group to paging.

## Alertmanager and kube-state-metrics wiring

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
The routing tree, the receivers and the rule conventions
are in `docs/archive/monitoring/m1-alertmanager.md`.

## Warning escalation

`WarningUnresolved` in `files/rules/alerting-meta.yaml` reads firing warnings from `ALERTS` and
escalates each one that holds for 48 hours, so it reaches Discord and email instead of
repeating in Discord alone (#8218). It moves the source's name and service to `escalated_from`
and `escalated_service`, and carries `service="alert-escalation"`, a tag no health gate reads.
To silence one escalation, match `escalated_from`. Every firing notification ends with a Karma
link, which `homelab.tmpl` filters to the escalated warning here, because `ALERTS` carries no
annotations to copy the runbook from. Such a warning repeats daily instead of every 6h.

The rule has no `for:`, because a Prometheus restart resets every alert's activation
(`docs/archive/monitoring/m6-retire-kuma.md`, Open question 9). It counts the
stored `ALERTS` samples of the last 48 hours against the Watchdog's instead, so a gap of
about 2 hours does not restart the age. Prometheus cannot see an inhibit, so each inhibit
whose target is a warning has a copy in `templates/alertmanager-secret.yaml.j2` that holds
the escalation.

## Host-plane rule tables

`WiredLinkDown` takes one copy per node whose host_vars set
`k3s_node_static_link`, reading that link's `carrier` and `operstate` (#5124).
`WiredGatewayUnreachable` takes the same nodes and reads the `wired-gateway` check, which pings
the gateway bound to that link, so a link that keeps carrier with no working path still pages.
`docs/deploy/host-packages.md` is the runbook for the reconcile and update pages.

## HostCheckOverdue and the systemd-units check

One `HostCheckOverdue` rule per host compares each check's timestamp with the
`homelab_check_deadline_seconds` the check declares, so a new producer is covered before
its own `Failed`/`NotReporting` pair exists (#6166). It cannot see a file that is gone,
because only a check's name says which series should exist, and it fires beside every
pair's stale arm. An Alertmanager inhibit keyed on `check` and `origin` mutes it wherever a
`*NotReporting` pair fires, shadow or not, so it pages alone only for a producer with no
pair (#6186).

`SystemdUnitsFailed` covers the other gap, a unit that fails with no hook or
verdict of its own: host-maintenance's `systemd-units` check counts every failed system unit
on each host every 5 minutes (#8219). It fires once per failed unit. A unit whose
`OnFailure=` Discord hook had paged when the check first found it failed carries
`paged_by="homelab-alert"` until it recovers. The hook is a `homelab-alert@` instance or the
unit's own `homelab-<name>-alert.service`, and a page that the hook's rate limit skipped
counts as paged. The label never changes mid-failure, because a changed label set would
resolve the firing alert. A black-hole route in `templates/alertmanager-secret.yaml.j2`
takes that label, so the unit pages once, and `WarningUnresolved` drops the label so its
escalation still pages.

The triage poll's hook-paged `SystemdUnitsFailed` also inhibits `ClaudeTriagePollNotReporting`
on the same `origin`, and that rule's `for: 7m` lets the source fire first at every phase of the
5-minute check, so a poll that fails every tick pages once
(`tests/services/alertmanager/test_alertmanager_triage_poll_inhibit.py`). A
pair with a `for:` is pending when `HostCheckOverdue` would fire, so `HostCheckOverdue` skips
a check whose pair is pending, and fires 2 minutes after the pair, held by it.
A check that writes a verdict exits 0 on a DOWN, as the weekly scans and `systemd-units` itself
do, so its unit fails only when no verdict was written and the verdict never pages twice. The
per-check literals and their pin tests stay, for the reason
`docs/archive/monitoring/m3-textfile-timer.md` gives under the deadline series.

`HostRebootOverdue` pages a reboot-class change that has waited 8 days. It ages the
change from `homelab_host_reboot_pending_since_seconds`, which a later package change never
moves. `homelab-reconcile-metrics.service` rewrites the reconcile file at boot, so a
`homelab_host_reboot_pending 1` does not outlive the reboot that cleared it (#6188). The rule's
15-minute `for` covers the scrapes between the boot and that unit.

## Scrape-target rules and their inhibits

Each `ScrapeTargetDown` rule has a `ScrapeTargetFlapping` twin with
the same job matcher and `service`. It pages a target that failed more than 30% of its scrapes
over 30 minutes and went down at least twice, with no 11-minute window of the 30 failing every
scrape. That is the flapping case the per-series 10-minute hold
never fires on (#6626). `tests/services/alert_rules/test_scrape_target_flap_rule.py` holds the two
sets equal.

- `BlackboxExporterDown` holds back `ScrapeTargetDown` for job `blackbox-ingress` through an
  Alertmanager inhibit, so a dead exporter pages once
  (`tests/services/alertmanager/test_alertmanager_blackbox_inhibit.py`).
- `FluxControllerDown`'s `up == 0` arm holds back `ScrapeTargetDown` for the same `job` and
  `instance`, so a dead Flux controller pages once, as a critical
  (`tests/services/alertmanager/test_alertmanager_flux_inhibit.py`).
- `PiHostDown` holds back `PiPortDead`, so a dead Pi pages as the host and not once per published
  port (`tests/services/alertmanager/test_alertmanager_pi_inhibit.py`). The inhibit has no `equal` list,
  because the two alerts share no `instance`, and the estate has one Pi.
- `AutofixBridgeDown` holds the `ScrapeTargetDown` rule for the same job through an inhibit in
  `alertmanager-secret.yaml.j2`, so one dead exporter pages once.

## Which rule file pages since which M6 batch

- `files/rules/scrape-targets.yaml` and `files/rules/log-pipeline.yaml` page since M6's batch A3
  Cutover-b.
- The two k3s-cron rule pairs in `files/rules/host-checks.yaml` page since M6's batch B1
  Cutover-1b.
- `files/rules/initial-setup-checks.yaml`, `other-setup-checks.yaml` and `pod-producers.yaml` hold
  the rules of M6 batches B2, B4 and B6b, and they page since the combined Cutover-1b.
  `EtcdRestoreDrillFailed` is critical, so a failed monthly drill pages Discord and email until
  a drill run passes.
- `files/rules/extra-probes.yaml` holds the rules for the 14 hand-written probes
  and the Pi's port arm. Its per-target alerts take `service` from the `blackbox-extra` and
  `blackbox-pi-ports` scrape jobs, so their rule labels carry none, and they page since M6's batch B8
  Cutover-b.
- `files/rules/pods.yaml` holds the rules for autofix-bridge, the two
  cloudflare-ddns Deployments and the pi-peer-backup CronJob, and they page since M6's batch B7
  Cutover-1b.
- M6's temporary no-pager guard rule, which paged a tile that was gone while its replacement rule was
  still shadow, left with B9's Cutover-1b, the last batch to hold a term in it.

## hosts.yaml

`files/rules/hosts.yaml` holds the host rules, one copy per host. Its disk, memory,
temperature and UPS rules replace monitor-bridge's `disk`, `memory`, `host_temp` and `ups`
checks and page since M6's batch A1 Cutover-b. Its Pi pressure rules replace the Prometheus half
of `pi_pressure` and page since B8's. `HostClockUnsynchronised` ports no bridge check: it pages
a host whose kernel reports its clock as not synchronized, or more than 0.5s off, for 15 minutes
(#8518). The generator renders each host its own copy, as for `host-checks`.

## blackbox-ingress

The `blackbox-ingress` probes are the only ones on the ingress names. Each target sets `service`, `module` and `page_tier`, and the `ingress-probes` rules take
`service` from the target rather than from a literal. `docs/archive/monitoring/m4-blackbox-ingress.md`
has the design.

## Per-workload service label

For `k8s/roles/observability/files/rules/workload-service.yaml`, kube-state-metrics
exports the `homelab/role` and `kustomize.toolkit.fluxcd.io/name` labels through its
`--metric-labels-allowlist`. It collects ReplicaSets only for `kube_replicaset_owner`, the hop
from a pod to its Deployment, and the `kube-state-metrics` scrape job drops the other
`kube_replicaset_*` families. It collects Jobs for `homelab:gate_job_duration_seconds`, the
duration of each soak, snapshot and verify Job a landing waits on (#5675), and the scrape job
keeps five `kube_job_*` families of the seventeen.
