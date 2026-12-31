# Alert Rules

Prometheus and the `loki-homelab` ruler evaluate the alert rules, and Alertmanager sends what
fires to Discord and email. This page says how an alert reaches you, which rule file holds which
alerts, which inhibits mute which alerts, and how a host check reports.
`k8s/roles/observability/CLAUDE.md` holds the rules for editing the alert plane.

## Alertmanager and kube-state-metrics wiring

kube-state-metrics collects CronJobs for their two run clocks, their creation time and whether
they are suspended. The Prometheus job drops every other CronJob family. `CronJobFailed` and
`CronJobStale`, in the `pods` rule group, read the two clocks of every CronJob that no other rule
judges, so a new CronJob needs no rule of its own. `CronJobNeverScheduled` covers a CronJob that
has no clocks yet: it fires three days after creation, or three days after the job was last
suspended. No rule reports a deleted CronJob, because every series goes with the object. The
`pods` group also reads the autofix-bridge exporter. The `pod-producers` group judges
configarr's sync Jobs from `kube_job_status_*`, selecting them by name, because
kube-state-metrics exports no Job labels.

Prometheus sends alerts to the role's Alertmanager and scrapes it as job `alertmanager`, which
carries no `origin` label, and `ScrapeTargetDown` pages a failed scrape.
An Alertmanager that crash-loops on `invalid state` after a Longhorn fault has a corrupt
`nflog` or `silences` file, and `docs/monitoring/alerting/healthchecks-io-deadman.md`, *When Alertmanager fails to
start*, has the recovery.
The routing tree, the receivers and the inhibits are in
`k8s/roles/observability/templates/config/alertmanager.yml.j2`.

## Rule conventions

The docstring of `scripts/validate/alert_conventions.py` lists the conventions that CI enforces on
every rule file. Two more need a reader:

- **A threshold that mirrors a value set elsewhere is a literal, and a test pins it to its source.**
  A rule file is plain YAML that Jinja never renders. A threshold that the rule itself owns carries a
  `# DECIDED:` comment instead.
- **An `absent()` arm over a scrape job's series carries `and up == 1`.** `ScrapeTargetDown` pages
  the failed scrape, so without the clause one fault pages twice. An `absent(up{job="…"})` arm needs
  no clause, because no other rule sees a job that left the config.

## Every alert takes a second reading before it posts

One bad reading that the next one clears posts nothing. Each kind of producer has one way to take
the second reading, and a check in CI refuses a new alert that has none:

| Producer | Second reading | Delay it adds | What refuses a new one without it |
|---|---|---|---|
| A Prometheus or Loki rule | `for:` plus the route's `group_wait` outlasts one reading | the `for:` | `scripts/validate/validate_lib/alert_retries.py`, in the alert-rule check |
| A host check that writes a verdict | `recheck_if_down` runs the script again after 60 seconds, and only the second run reports | 1 minute plus one run | `scripts/renderer/renderer_lib/host_retries.py`, when the host package renders |
| A host unit that fails | the 5-minute `systemd-units` check starts an Ubuntu job, or a homelab job marked `X-HomelabRerun=yes`, again once in 6 hours, and `SystemdUnitsFailed` reports it until a run succeeds. A unit with an `OnFailure=` hook gets no run from the check | none: `SystemdUnitsFailed` already holds 10 minutes | the same render check, for a homelab job; an Ubuntu job needs nothing |
| A Claude user timer | the unit runs again after 60 seconds, and `unit-verdict` in the dotfiles repo writes only the second failure | 1 minute plus one run | the alert-rule check, and `tests/unit-verdict.test.js` in the dotfiles repo |
| A monitor-bridge check | the next 5-minute cycle reads the source again before the rule's `for:` ends | the `for:` | the alert-rule check |
| A Home Assistant phone alert | a `delay_on` on the template sensor, or a `for:` on the trigger | 30 seconds to 30 minutes | `k8s/roles/home-assistant/tests/alerts/test_phone_alerts_take_a_second_reading.py` |
| Airflow's warehouse freshness ping | the task reads the ledger four times, 5 minutes apart, and only the last read sends `/fail` | 15 minutes | nothing: it is one task |

A lasting fault still posts. The second reading stands whatever it says, and a check that cannot
read its source reads as down.

Some alerts post on one event, by decision. `SINGLE_READING` in `alert_retries.py` names each such
rule, `one_failure_pages:` in a `component.yml` names each such unit, and `SINGLE_READING` in the
Home Assistant test names each such phone message, with the reason beside it. They are of three
kinds:

- **A second run is unsafe.** Examples are the weekly reboot, a k3s restart, and an agent session
  that lands pull requests.
- **The alert reports something that happened.** Examples are a process killed for memory, a change
  to cluster permissions, and a credential found in a transcript.
- **A second reading comes too late to help.** These are two phone messages from Home Assistant:
  the power cut, because the servers shut down 8 minutes later, and the advice to close the window,
  because the next outdoor reading can be an hour away.

A `second_reading:` line in a `component.yml`, or a `CONFIRMED` row in `alert_retries.py`, says
where the second reading comes from when the check cannot see it.

To take one reading from a check by hand, set `HOMELAB_RECHECK=1` in its environment.

## Warning escalation

`WarningUnresolved` in `files/rules/alerting-meta.yaml` reads firing warnings from `ALERTS` and
escalates each one that holds for 48 hours, so it reaches Discord and email instead of
repeating in Discord alone. It moves the source's name and service to `escalated_from`
and `escalated_service`, and carries `service="alert-escalation"`, a tag no health gate reads.
To silence one escalation, match `escalated_from`. Every firing notification ends with a Karma
link, which `homelab.tmpl` filters to the escalated warning here, because `ALERTS` carries no
annotations to copy the runbook from. Such a warning repeats daily instead of every 6h.

The rule has no `for:`, because a Prometheus restart can reset an alert's activation. It counts the
stored `ALERTS` samples of the last 48 hours against the Watchdog's instead, so a gap of
about 2 hours does not restart the age. Prometheus cannot see an inhibit, so each inhibit
whose target is a warning has a copy in `templates/config/alertmanager.yml.j2` that holds
the escalation.

The `loki-homelab` ruler never writes `ALERTS`. monitor-bridge reads the ruler's firing alerts each
cycle and serves them as `homelab_log_alert`
(`k8s/roles/monitor-bridge/files/log_alerts.py:firing`). `WarningUnresolved` has a second arm that
reads that series for the log warnings it names one by one: `LokiSecurityLogSilent`,
`TftAssistantCrawlFailing`, `KarakeepTaggingFailing`, `ConfigarrSyncLoggedError`,
`CloudflareDdnsUpdateFailing` and `CloudflareDdnsUpdateSilent`. The other log warnings do not
escalate.

- The arm counts the series' samples of the last 48 hours against `up` of the `monitor-bridge` job,
  so a gap of about 2 hours does not restart the age, and minutes with monitor-bridge down do not
  count.
- The series carries no `machine` or `job` of the rule's own, so the page for a silent security log
  does not name the log. The warning, which keeps posting beside the page, does.
- Only a warning with no `for:` belongs in the arm. A `for:` starts again at each Loki restart.
- `CrowdsecRefreshFailing` has `for: 2h`, so `homelab-logs.yaml` carries a `WarningUnresolved` rule
  of its own for it. That rule repeats the warning's expression as of now and as of 12h, 24h, 36h
  and 48h ago, and it sums over pods, because a rollout renames them. An inhibit holds the warning
  while that rule fires.
- `tests/services/alertmanager/test_log_warning_escalation.py` fails on a second copy, and on a
  named warning that gains a `for:`.

The Alert History board and `probe.py alerts` show log alerts from the same series. The name is its
own, so the deploy soak and `probe.py health`, which read `ALERTS`, do not count them.

## Wired-link and updater rules

`WiredLinkDown` reads every node whose host_vars set
`k3s_node_static_link`, reading that link's `carrier` and `operstate`.
`WiredGatewayUnreachable` takes the same nodes and reads the `wired-gateway` check, which pings
the gateway bound to that link, so a link that keeps carrier with no working path still pages.
`docs/deploy/host-packages.md` is the runbook for the reconcile and update pages.

## The producer metric contract

A host check reports through one file in `/var/lib/node-exporter-textfile/`, which node_exporter
serves with `origin` set to the host. A shell check sources
`hosts/components/check-lib/files/homelab-check-lib.sh` and calls `write_check_textfile`. A Python
check calls `hosts/lib/host_lib.py:write_check_textfile`.

A *check file* carries a verdict and follows this whole section. A *gauge set*, such as
`claude_cgroup.prom`, carries measurements only. It writes no `homelab_check_*` series, because the
rule that reads it owns its absence, and it follows the rules for the write and the directory.

**The series.** Each is labelled `check="<check>"`, with one check name per verdict:

- `homelab_check_success` is 1 when the verdict is up and 0 when it is down.
- `homelab_check_last_run_timestamp_seconds` is the Unix time the verdict was taken.
- `homelab_check_deadline_seconds` is the longest legitimate gap between two writes.
- `homelab_check_duration_seconds` is optional, and no rule reads it.

Every producer writes the same HELP and TYPE lines for these. node_exporter drops a family whose
lines differ from an earlier file's. Detail gauges may follow, with HELP and TYPE lines of their own.

**The cause of a down verdict.** A check names it with a fixed short word, and the library writes
it as `homelab_check_detail{check="<check>",detail="<word>"}` while the verdict is down. A shell
check sets `CHECK_CAUSES`, and a Python check passes `causes=`. A word never holds free text or a
file name, because the alert prints it in Discord. `CheckFailed`, `AideCheckFailed` and
`RkhunterScanFailed` print the words as `Cause:` at the start of their description, and
`LonghornBackupHealthFailed` names the word in its summary. `aide-check`, `rkhunter-check`,
`checkout-sync` and `longhorn-backup-health` write one.

**The write.** Take the verdict, then the timestamp, then write the file, then send any off-site
ping, so a slow ping cannot age the timestamp. Write to a temporary file in the same directory
whose name does not end in `.prom`, set mode 0644, then rename it. The collector runs as an unprivileged uid
and never reads half a file. The agent user cannot create a file there, so the library rewrites in
place the file that the host package creates for it. A run that the boot grace skips writes nothing.

**The directory** is root, group `sys_user`, mode 2775. A `tmpfiles.d` line in each component whose
check runs as `sys_user` sets that. A writer never creates the directory, so a host with no exporter
fails loudly. A sandboxed unit writes to its own state directory, and `hosts/lib/publish-textfile`
copies that file as root.

**The exit code.** A run that wrote a DOWN verdict exits 0, unless its unit sets
`Restart=on-failure` to rerun until the check reads up. Any other non-zero exit leaves the unit
failed, and `SystemdUnitsFailed` pages the same fault again.

**The deadline.** A check that runs every few minutes uses 2 × its period, plus its longest run,
plus 300s. That covers one skipped run, the scrape and the rule evaluation. A slower check uses its
period plus a margin.

**The rules.** A check needs no rule of its own. Its component names it under `checks:`, and
`CheckFailed` and `CheckNotReporting` watch it (*The installed check list*). A unit that writes from
`ExecStartPost=` can only write success 1, so `CheckFailed` never fires on it.

**What a missing series means**, for a check the host's list names:

- No fresh timestamp, no deadline series or no success series: `CheckNotReporting` pages.
- No series at all, because the exporter is down: `ScrapeTargetDown` pages alone.
- `homelab_check_disarmed` at 1: the producer is switched off on purpose, and no rule pages.

## HostCheckOverdue and the systemd-units check

One `HostCheckOverdue` rule per host compares each check's timestamp with the
`homelab_check_deadline_seconds` the check declares, so it covers a producer that no component
lists. It cannot see a file that is gone, because only a check's name says which series should
exist. It also fires on a stale file that `CheckNotReporting` pages. An Alertmanager inhibit keyed
on `check` and `origin` mutes it wherever a `*NotReporting` rule fires, so it pages alone only for
a check the host's list leaves out.

`SystemdUnitsFailed` covers the other gap, a failed unit with no verdict of its own:
host-maintenance's `systemd-units` check counts every failed system unit on each host every 5
minutes, and starts a failed job once more when a repeat is safe. It fires once per failed unit.

It is the one report of most failed host jobs, because they name no `OnFailure=` hook. A message
arrives after about 25 minutes and repeats every 6 hours while the unit stays failed. A job that
repairs itself posts nothing.

Some jobs keep a `homelab-alert@` hook, which posts at once
(`hosts/components/failure-alert/component.yml`). The builder, the signer and the promotion after
the reboot window ring the phone. The Renovate agent, a Claude landing and a triage run are unsafe
to run twice. A black-hole route in `templates/config/alertmanager.yml.j2` takes the
`SystemdUnitsFailed` of each, so each posts once, and `WarningUnresolved` still escalates after
48 hours
(`tests/services/alertmanager/test_alertmanager_routing.py::test_the_jobs_that_page_from_their_own_hook_reach_only_the_blackhole`).
The Remote Control host restarts without limit, so it never stays failed, and its own alert unit
is its one report.

The triage poll's `SystemdUnitsFailed` also inhibits `ClaudeTriagePollNotReporting` on the same
`origin`, and that rule's `for: 7m` lets the source fire first at every phase of the 5-minute
check, so a poll that fails every tick posts once
(`tests/services/alertmanager/test_alertmanager_inhibits.py`). That
rule is pending when `HostCheckOverdue` would fire, so `HostCheckOverdue` skips a check with a
pending `*NotReporting` rule, and fires 2 minutes after that rule, held by it.
A check's unit therefore fails only when no verdict was written (*The producer metric contract*,
the exit code), so one verdict never pages twice.

`HostRebootOverdue` pages a reboot-class change that has waited 8 days. It ages the
change from `homelab_host_reboot_pending_since_seconds`, which a later package change never
moves. `homelab-reconcile-metrics.service` rewrites the reconcile file at boot, so a
`homelab_host_reboot_pending 1` does not outlive the reboot that cleared it. The rule's
15-minute `for` covers the scrapes between the boot and that unit.

## The installed check list

Each host package installs `homelab-expected-checks.prom`, a static textfile with one
`homelab_check_expected_deadline_seconds` series per check the host runs. It answers the two
reasons `HostCheckOverdue` is only a backstop. The list says which series should exist, so a file
that is gone is noticed. It also carries the deadline, so a check that loses its own is noticed.

A component names its checks under `checks:`, each with the timer that runs it, its schedule, one
`about:` line that both alerts print, its severity when that is `critical`, and `own_rule` when
another alert judges its verdict. The `about:` line and the unit ship on a second series, `homelab_check_info`,
because a label of the first would become a label of the alert.
`scripts/renderer/renderer_lib/host_checks.py` lists a check only where the package enables the
timer.

That entry is the only place a listed check's schedule and deadline are written:

- `on_calendar` is the timer's `OnCalendar=`. `every: <N>min` is for a timer that counts from its
  last run instead.
- `deadline_s` is the longest gap between two verdicts that is still normal. A schedule that
  repeats every N minutes leaves it out and gets two periods plus 300 seconds, so one missed run
  does not page.
- When two checks share a timer, one entry holds both values and the other reads them.

The component's timer, unit and script read the entry as `checks["<check>"].deadline_s`, and the
renderer writes the whole timer when the component ships no file for it. The render reads both
values back from the packaged files, and fails when one differs from the entry.
`hosts/tests/host_checks/test_expected_checks.py` fails a timer that writes a check no component
lists.

Two rules read the list, in `files/rules/expected-checks.yaml`, and page every check on it:

- `CheckFailed` fires on a listed check whose last verdict is down. The rule has no `for:`, because
  the check took its second reading on the host before it wrote the verdict.
- `CheckNotReporting` fires on a listed check whose last run is older than its deadline, whose file
  is gone, which never ran, or whose file lost its verdict or its deadline. It also fires when a
  host exports no list. A check with no result is late one deadline after its last run, or after
  the list first named it.

The critical `CheckNotReporting` holds 15 minutes past the deadline, because the first run after a
boot can be that late. A stopped check therefore rings its deadline plus 15 minutes after its last
run: 40 minutes for a 1500 s deadline. A host with no list rings after 30 minutes, and only the
critical copy reports it. The warning copy has no `for:`, and the 15-minute wait of a warning
delays its message.

No other rule may name a check that is on the list, apart from the check's own `own_rule`
(`hosts/tests/host_checks/test_expected_checks.py::test_only_a_checks_own_rule_names_it`).
`CheckFailed` leaves these verdicts to their own alert, through `own_rule`:

- `systemd-units`: `SystemdUnitsFailed` fires once per failed unit and holds 10 minutes.
- `longhorn-backup-health`: `LonghornBackupHealthFailed` fires once per class of problem, and
  `LonghornRestoreTestFailed` once per volume that failed its restore test and the retry.
- `wired-gateway`: `WiredGatewayUnreachable` holds 3 minutes and yields to a link that is down.
- `pi-watchdog-health` and `pi-audit-health`: each `Failed` rule holds 30 minutes.
- `aide-check` and `rkhunter-check`: `AideCheckFailed` and `RkhunterScanFailed` carry
  `escalate: "false"`.
- `github-ruleset-drift`, `github-interaction-limit`, `renovate-running` and `renovate-lookups`: each
  verdict is about GitHub and not about the host, so its rule carries `service: github`.

The list leaves these checks out:

- `claude-triage-poll`: its rule holds 7 minutes so that `SystemdUnitsFailed` fires first.
- The dotfiles user timers, the credential scan among them: chezmoi installs them, no host package
  knows them, and a missing file is legitimate. The scan's severity follows its exit status.
- `iscsi-sessions` and `ghcr-mirror-pull`: sidecars of the `node-exporter`
  role write them, so no host package ships their producer.

## Timers that need no deadline of their own

A failed run pages through `SystemdUnitsFailed` or the unit's `OnFailure=` hook. A timer
that stops firing needs a deadline: a `homelab_check_deadline_seconds` series, a rule on the
series it writes, or a Healthchecks.io check. The timers below have none, for the reason each
entry gives. A timer that is not listed here and has no deadline is a gap to file.

Covered by a signal downstream of the timer:

- `homelab-pi-gz-integrity` (daniel-pi0) writes the verdict that `pi-sd-health` reads.
  `pi-sd-health` reports `down` on a verdict older than
  `hosts/components/pi-heartbeats/component.yml:optimize_pi_gz_integrity_max_age_h`, and
  `CheckFailed` pages it.
- `homelab-log2ram-hold` (daniel-pi0) also runs at every boot. An upgrade that gets past
  the hold unmounts the `/var/log` tmpfs, which `CheckFailed` pages for `pi-sd-health`.
- `homelab-updater-poll` (every host) only shortens the wait for a published package.
  `homelab-updater.timer` still runs, daily on daniel-pi0 and every 5 minutes on the two nodes,
  and `HostUpdateStale` pages an updater with no success inside the host's `limit_seconds`.
- `homelab-promote-window-end` (daniel-box) promotes what merged in the weekly no-promotion
  window. After a missed run those commits wait for the next merge, and `PromotionStalled` pages
  a green commit that prod lacks.
- `homelab-crowdsec-probe` (daniel-pi0) exists only as evidence for the `crowdsec-verify`
  Job. The Job fails, naming the evidence channel, when Prometheus counted no probe answer
  from the Pi (`k8s/roles/crowdsec/files/crowdsec_verify.py:COUNTER`).

A missed run delays work and hides no damage:

- `homelab-backprop` (daniel-box) files regression findings once a week. The alerts it
  reads already paged when they fired, so a missed week costs only the findings.
- `homelab-board-sync` (daniel-box) writes the Project board, which nothing reads as
  truth. The issues and their `Claim:` comments stay authoritative.
- `homelab-claude-agent-browser` (daniel-box, daniel-server) converges the homelab-ui
  toolchain. A stopped timer leaves the last installed toolchain in place, and the next run
  catches up on a pin bump.
- `homelab-claude-rc-restart` (daniel-box, daniel-server) is a weekly `try-restart` that
  adopts an update. A miss only delays the update, and a deadline would page from the
  install until the first run.
- `homelab-kernel-upgrade` (daniel-pi0) installs kernel packages before the Sunday reboot.
  A missed Sunday leaves the kernel one week older. A hand stop lasts until the next package
  install, and `hosts/lib/tests/host_baselines/test_pi_kernel_window.py` holds the enable link.

Two timers from the same survey are not exempt:

- `homelab-pi-journal-warnings` (daniel-pi0) has a deadline of its own.
  `CheckNotReporting` pages a stopped timer, because a stopped copy would
  otherwise show only after the hard reboot the copy exists for. A failed copy fails the
  unit, which `SystemdUnitsFailed` pages.
- `homelab-claude-config-render` (daniel-box) has a deadline of its own.
  `CheckNotReporting` pages a stopped timer, because the triage and Renovate
  sessions would otherwise keep reading old settings with no signal.

## Scrape-target rules and their inhibits

`ScrapeTargetDown` and `ScrapeTargetFlapping` each read every target, and both take their
`service` from `homelab:scrape_job_service:info`. `ScrapeTargetFlapping` pages a target that
failed more than 30% of its scrapes over 30 minutes and went down at least twice, with no
11-minute window of the 30 failing every scrape. That is the flapping case the per-series
10-minute hold never fires on.
`tests/services/alert_rules/test_scrape_target_rule_jobs.py` holds the two alerts to one mute and
one service join.

- `BlackboxExporterDown` holds back `ScrapeTargetDown` for the jobs `blackbox-ingress` and
  `blackbox-extra` through an Alertmanager inhibit, so a dead exporter pages once
  (`tests/services/alertmanager/test_alertmanager_inhibits.py`).
- `FluxControllerDown`'s `up == 0` arm holds back `ScrapeTargetDown` for the same `job` and
  `instance`, so a dead Flux controller pages once, as a critical
  (`tests/services/alertmanager/test_alertmanager_inhibits.py`).
- `AutofixBridgeDown` holds back `ScrapeTargetDown` for the same job through an inhibit in
  `alertmanager.yml.j2`, so one dead exporter pages once.

## Which rule file holds which rules

- `files/rules/scrape-targets.yaml` and `files/rules/log-pipeline.yaml` hold the scrape-target
  and log-pipeline rules.
- `files/rules/expected-checks.yaml` holds `CheckFailed` and `CheckNotReporting`.
- `files/rules/host-checks.yaml` holds each `own_rule`, `HostCheckOverdue`, and the host rules that
  read something other than a listed check.
- `files/rules/pod-producers.yaml` holds the pod-producer rules.
- `files/rules/extra-probes.yaml` holds the rules for the hand-written probes. Its per-target
  alerts set `service` to `{{ $labels.service }}`, which the `blackbox-extra` scrape target sets.
- `files/rules/pods.yaml` holds the rules for autofix-bridge and every CronJob that no other
  rule judges.

## hosts.yaml

`files/rules/hosts.yaml` holds the host rules. Its disk, memory,
temperature and UPS rules cover the two cluster nodes, and its Pi pressure rules cover the Pi's
memory and disk. `HostClockUnsynchronised` pages a host whose kernel reports its clock as
not synchronized for 15 minutes. A rule about several hosts takes `service` from `origin`, as
in `host-checks`.

## blackbox-ingress

The `blackbox-ingress` probes are the only ones on the ingress names. Each target sets `service`, `module` and `page_tier`, and the `ingress-probes` rules take
`service` from the target rather than from a literal.

## Per-workload service label

For `k8s/roles/observability/files/rules/workload-service.yaml`, kube-state-metrics
exports the `homelab/role` and `kustomize.toolkit.fluxcd.io/name` labels through its
`--metric-labels-allowlist`. It collects ReplicaSets only for `kube_replicaset_owner`, the hop
from a pod to its Deployment, and the `kube-state-metrics` scrape job drops the other
`kube_replicaset_*` families. It collects Jobs for the configarr and zot-tagger rules and for
`K3sUpgradeJobFailed`, and the scrape job keeps five `kube_job_*` families of the seventeen.

## The role doc's alert-plane rules in full

`k8s/roles/observability/CLAUDE.md` keeps one short rule under each heading below. The sections after this one keep the full text of each rule, with the tests that enforce it.

## A summary reads `<service or host>: <what is wrong>` and fits its cap once rendered

The subject is the rule's own `service` label, an inventory host, or labels of the firing series, and
`tests/services/alert_rules/test_alert_runbook_urls.py::test_every_alert_summary_opens_with_its_service_or_host_is_clean`
fails any other shape. A summary holds a `: `, so its YAML scalar is quoted or folded.
A summary fits `SUMMARY_CAP` as rendered, and
`tests/services/alert_rules/test_alert_runbook_urls.py::test_every_alert_summary_fits_the_cap_once_rendered_is_clean`
measures the `summary` a promtool test's `exp_annotations` holds, so a templated summary's
render needs a test case that asserts it.

## To change the notification text, edit homelab.tmpl and rewrite the renders

`files/alertmanager/homelab.tmpl` writes
the Discord and email bodies, and `k8s/roles/observability/tests/alertmanager/` holds
seven alert groups with the text each body must render for them.
`scripts/validate/notification_renders.py:render_problems` fails any difference. To change the
text, edit the template, run `uv run python scripts/validate/alert_rules.py --write-renders`,
and review the rewritten `.txt` files.

## The weekly reboot mutes every page but the Watchdog and a rule that carries `mute: "false"`, and the Pi has an earlier mute

The `weekly-reboot` time
interval derives from the reboot cron's `weekly_reboot_*` values and the mute's lead and
recovery allowance in `estate/vars.yml`. A schedule written here as a literal would stop
following the reboot.
`tests/services/alertmanager/test_alertmanager_reboot_mute.py::test_moving_the_reboot_moves_the_mute`
holds the interval to that sum, and
`tests/services/alertmanager/test_alertmanager_routing.py::test_every_route_a_paging_alert_reaches_is_muted_unless_it_opts_out`
walks the routing tree to prove the alerts reach the mute.

A rule that carries `mute: "false"` posts when it fires, reboot or not. The label is for a critical
on one event, which clears with its window. A fault that stays needs no label, because an alert
still firing when the mute ends posts then. The rules that carry it are in `homelab-logs.yaml`, and
`tests/services/alertmanager/test_alertmanager_routing.py::test_only_the_named_rules_post_through_the_reboot`
names them.

daniel-pi0's alerts are also muted from its kernel install to the reboot. The Pi installs
kernel packages `pi_kernel_upgrade_lead_minutes` before the reboot's cron, and the install
saturates its SD card. The `pi-kernel-upgrade` interval runs from that start to the opening
of `weekly-reboot`, and only the `service="daniel-pi0"` route carries it. The Pi's timer and the
interval read the one variable in `estate/vars.yml`.
`tests/services/alertmanager/test_alertmanager_reboot_mute.py::test_the_pi_kernel_install_starts_when_its_mute_opens`
holds the two together.

## One fault on every host is one message, so each grouping route nests the paging routes

Alertmanager groups by `alertname` and `service`,
and a host-plane rule's `service` is its host. The route for a `service` that names an
inventory host groups by `alertname` and `check`, and the title lists the hosts the group carries.
`check` keeps two failed checks in two messages, because both fire as `CheckFailed`.
The route for `WarningUnresolved` groups by `escalated_from` and `check`, so one message names the
warning it escalates and lists the services. The route for `IngressProbeFailed` groups by `alertname`
alone too, because an edge or DNS fault fails many probes at once. Each grouping route nests the
paging routes, because an alert stops at the first route it matches.
`tests/services/alertmanager/test_alertmanager_grouping.py::test_a_host_plane_alert_groups_by_alertname_and_check_across_hosts`
walks the tree with inheritance.

daniel-pi0's warnings share one message, grouped by `service`. After the first notice, that group
sends at most one message per `pi_pace`. When the Pi is
short of memory its alerts clear and fire again within minutes, and each change was a message.
The Pi's critical alerts keep the root pace. No message announces an alert that fires and clears between two of those messages.
`probe.py alerts` still lists it.
`tests/services/alertmanager/test_alertmanager_grouping.py::test_the_pis_warnings_share_one_message_at_a_slower_pace`
holds the pace.

The four warnings for a pod, a Deployment or a DaemonSet that is not running share one message,
whatever the workload: `K8sContainerCrashLooping`, `K8sDaemonSetUnavailable`,
`K8sDeploymentReplicasUnavailable` and `K8sDeploymentZeroAvailable`. One node or storage fault fires
several of them on many workloads.
`tests/services/alertmanager/test_alertmanager_grouping.py::test_the_workload_warnings_share_one_message`
holds the group. `FluxNotReady` sends at most one message per 30 minutes after its first, because
the Kustomizations behind one stalled one turn not ready one at a time.

## A warning waits 15 minutes and posts no resolved notice; only a firing critical mentions

A new group of warnings waits 15 minutes before its first Discord message, so a warning that
clears inside that time posts nothing. A critical keeps
the root `group_wait`, with one exception: `IngressProbeFailedCritical` waits two minutes longer, so
a probe that recovers in that time posts nothing. The wait is Alertmanager's and not the rule's
`for:`, because the deploy soak waits on a pending alert for as long as the longest such `for:`.
A warning that joins a group already open goes out at that group's next flush, one
`group_interval` later at most.
`tests/services/alertmanager/test_alertmanager_grouping.py::test_a_warning_waits_fifteen_minutes_before_its_first_message`
holds the wait.

A rule that reports one event must therefore stay firing for longer than the wait. It is either
critical, or it reads a window well over 15 minutes, as `ContainerOOMKilled`,
`ClaudeCgroupMemoryEvent` and `PiUndervoltage` read one hour, or it sets `keep_firing_for`, as
`K3sUnplannedRestart` and `OtelCollectorExportFailing` do for 20 minutes.

Discord gets no resolved notice for a warning. A critical posts through the `discord`
receiver, which sends both the firing and the resolved message. Every other alert posts through
`discord-warnings`, the same webhook with `send_resolved: false`. No group holds both severities,
because each critical route stops a critical before the warning route. Email carries only
critical alerts, and its receiver sends no resolved message either
(`tests/services/alertmanager/test_alertmanager_routing.py::test_email_reports_no_resolved_alert`).
So Discord alone says that a critical cleared. An escalated warning is a critical
`WarningUnresolved`, so its resolved notice posts.
`tests/services/alertmanager/test_alertmanager_routing.py::test_only_a_critical_posts_that_it_cleared`
holds the split.

A Discord message that carries at least one firing critical has `@everyone` as its `content`,
which `homelab.mention` in `homelab.tmpl` renders. A warning and a resolved message carry no
mention, so a channel set to notify on mentions alone notifies for a firing critical alert and
for the failure page of each job `hosts/components/failure-alert/component.yml` lists.

## A warning that fires for 48 hours pages as a critical; a rule opts out with `escalate: "false"`

*Warning escalation*, earlier on this page, covers how `WarningUnresolved` escalates. Shadow
and drill alerts never escalate, and neither does a rule labelled `escalate: "false"`. Such a rule
holds until a person acts, or longer than 48 hours after a fix. `K8sJobCreationRateHigh` is exempt
because it stays a warning.
`tests/services/alertmanager/test_warning_escalation_exemptions.py:HOLDS_BY_DESIGN` lists the exempt
rules. Its module holds that list to the
rules, and fails an inhibit on a warning with no copy in
`templates/config/alertmanager.yml.j2`. A warning from the log store escalates only when
`homelab-logs.yaml` carries a copy of it (*Warning escalation*).

## A new host takes a host-table entry, then every rule the host check names

A node has no workload-service join, so a rule about several hosts is written once and takes
`service` from the series' `origin` label (`scripts/lib/host_alerts.py:HOST_SERVICE`). Its
matchers pick the hosts, by scrape job where every host of a job runs the producer and by a list
of names where only some do. A value that differs by host, such as a link name or an update limit,
keeps a rule of its own with a literal `service`.

A `# hosts:` comment above such a rule names the hosts it must reach: every host, a list, a scrape
job, a host-package component or a host_vars key.
`scripts/validate/validate_lib/host_rules.py:host_rule_problems` compares each comment with the
rule's matchers, inside the `validate-alert-rules` hook. It fails a host the matchers skip, and a
link device or an update limit that differs from the inventory. It also fails an inventory host
that `k8s/roles/observability/defaults/main.yml:observability_expected_hosts` does not list, so
every host pages for its reconcile and its updates.
`docs/deploy/host-packages.md` is the runbook for both pages.

The soak Job leaves a rule that takes `service` from `origin` out of every deploy's wait, because
no deploy tag is a host.

## A new scrape job needs its owner in `homelab:scrape_job_service:info`

That recording rule in `files/rules/scrape-targets.yaml` maps each scrape job to the service that
owns it, because a static scrape job has no other source for one. Its last line catches a job that
no other line names, with `service="unmapped"`.
`tests/services/alert_rules/test_scrape_target_rule_jobs.py` fails until every rendered job is on
exactly one line. *Scrape-target rules and their inhibits*, earlier on this page, covers the two
alerts that read the mapping and the inhibits that make one dead exporter page once.

## `HostCheckOverdue` is the backstop, and a new host check needs a `checks:` entry

*HostCheckOverdue and the systemd-units check* and *The installed check list*, earlier on this
page, hold the full text. The entry matters because `HostCheckOverdue` cannot see a file that is
gone.
`tests/services/alertmanager/test_alertmanager_routing.py::test_the_jobs_that_page_from_their_own_hook_reach_only_the_blackhole`
holds the route that keeps a hook-paged unit failure from paging twice.

## An Alertmanager config edit stays in Jinja raw blocks, and a rule group ships only once named

Alertmanager's config, credentials included, is the `alertmanager-config` Secret, and every Go template
expression in it sits in a Jinja raw block. Each rule group is a plain-YAML file in
`files/rules/` with a promtool test in `tests/rules/`, and ships only once
`observability_rule_groups` names it.

## A dead node exporter pages once, through `ScrapeTargetDown`

A missing-data arm in `hosts.yaml` starts from `up == 1`, so it fires only while the scrape
succeeds and the series is absent. No Alertmanager inhibit is needed. A node target that leaves
discovery has no `up` series, and `CheckNotReporting` fires for that host as a critical.

## A new routed entry reloads Prometheus, because `blackbox-ingress` renders one target per entry

The job is hand-written in `k8s/roles/observability/templates/config/prometheus.yml.j2` and renders one target per entry the
`ingress_probe_targets` filter yields. An entry opts out with `probe: false`. A new routed
entry therefore changes `prometheus.yml`, which Prometheus reloads without a restart. The
`observability-verify` Job fails the deploy when the running config does not take the edit
(`k8s/roles/observability/tests/test_observability_verify.py::test_a_config_that_never_loads_fails`).
`tests/services/scraping/test_blackbox_ingress_targets.py` pins the targets to the entries with
a hostname.

## A per-workload alert takes its `service` label from a recording rule, and Jobs run `restartPolicy: Never`

`k8s/roles/observability/files/rules/workload-service.yaml` records one series per
Deployment, DaemonSet, pod and CronJob, each carrying the deploy tag as `service`. A Deployment
or DaemonSet with no label resolves through a literal override table in the rule, then to `k3s`
in the add-on namespaces, then to `unmapped`. A CronJob's tag is its name less the suffix that
names the job, which
`tests/services/alert_rules/test_pods_rule_literals.py::test_every_rendered_cronjob_fits_the_two_cronjob_rules`
holds to the role that renders it.
`tests/k8s/workloads/test_workload_service_overrides.py` derives the table from the render. The
pod mapping leaves out Job-owned and ownerless pods outside the add-on namespaces. That holds
only while every rendered Job runs under `restartPolicy: Never`, which the
`job-restart-policy-is-never` row of `tests/k8s/rendered_properties/test_rendered_properties.py` enforces.

## Prometheus keeps only the `claude_code_*` names from the collector, so a forged series fires no alert

The fenced triage and
Renovate sessions export here, and they read untrusted text. A metric they forged under any
other name could fire a routed triage alert
(`hosts/tests/claude_code/test_claude_triage_alert_inputs.py::test_no_routed_alert_reads_a_series_a_session_can_send_is_clean`).

## Content logging is on, so Loki's retention is as sensitive as the transcripts

`OTEL_LOG_USER_PROMPTS`, `OTEL_LOG_ASSISTANT_RESPONSES`, `OTEL_LOG_TOOL_DETAILS` and
`OTEL_LOG_TOOL_CONTENT` are all `1`, so prompts, responses and tool output land in Loki
**verbatim**. That is why the OTLP port is bound to loopback
(`estate/vars.yml:observability_otlp_host_ip`).
