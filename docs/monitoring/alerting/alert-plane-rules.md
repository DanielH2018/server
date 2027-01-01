# Alert Rules

Prometheus and the `loki-homelab` ruler evaluate the alert rules, and Alertmanager sends what
fires to Discord and email. This page says how an alert reaches you, which inhibits mute which
alerts, and how a host check reports.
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
| A host check that writes a verdict | `recheck_if_down`, which `finish_check` calls, runs the script again after 60 seconds, and only the second run reports | 1 minute plus one run | `scripts/renderer/renderer_lib/host_retries.py`, when the host package renders |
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

## How an alert becomes a message

Alertmanager groups alerts by name, `check` and `escalated_from`, and a group is one message whose
title lists the services and hosts:

- One alert on several services or hosts is one message, so an edge or DNS fault that fails many
  probes at once is one message.
- Two failed checks are two messages, because both fire as `CheckFailed` and `check` differs.
- An escalated warning has a message of its own, because `escalated_from` names it.
- The four warnings for a workload that is not running share one message: `K8sContainerCrashLooping`,
  `K8sDaemonSetUnavailable`, `K8sDeploymentReplicasUnavailable` and `K8sDeploymentZeroAvailable`.

A new group of warnings waits 15 minutes before its first message. `IngressProbeFailedCritical` waits two minutes longer than other critical alerts.
A rule about one event must therefore stay firing for longer than the warning wait. It is critical,
or it reads a window well over 15 minutes, or it sets `keep_firing_for`.

An alert that stays open posts again once a day.

A rule that carries `shadow: "true"` posts nothing. It still fires, so the Alert History board and
`probe.py alerts` keep each episode, and it never escalates. `ClaudeCgroupMemoryEvent` is the one
such rule, and `ON_RECORD` in `tests/services/alertmanager/test_alertmanager_routing.py` names it, so
a new one fails that test until it is added there.

Three receivers post to the one Discord webhook, because `send_resolved` belongs to the receiver:

| Receiver | Takes | Posts that it cleared | Mails |
|---|---|---|---|
| `critical` | every other critical | yes | yes |
| `critical-event` | a rule that carries `mute: "false"` | no | yes |
| `warning` | every other alert | no | no |

An email never says that an alert cleared. Only a firing critical carries `@everyone`. Its headline
is the summary of the first firing critical, with the count of firing alerts when there are several,
and it is also the email subject. The email body states each start time in Central time.

The weekly reboot mutes every alert but the Watchdog and a rule that carries `mute: "false"`.
The label is for a critical
on one event. A critical that lasts needs no label, because it posts when the mute ends.

The routes and the reasons are in `k8s/roles/observability/templates/config/alertmanager.yml.j2`,
and the tests under `tests/services/alertmanager/` hold them.

## Warning escalation

`WarningUnresolved` in `files/rules/alerting-meta.yaml` reads firing warnings from `ALERTS` and
escalates each one that holds for 48 hours, so it reaches Discord and email instead of
repeating in Discord alone. It moves the source's name and service to `escalated_from`
and `escalated_service`, and carries `service="alert-escalation"`, a tag no health gate reads.
To silence one escalation, match `escalated_from`. Every firing notification ends with a Karma
link, which `homelab.tmpl` filters to the escalated warning here, because `ALERTS` carries no
annotations to copy the runbook from.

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
`hosts/components/check-lib/files/homelab-check-lib.sh` and ends with `finish_check CHECK VERDICT`,
which takes the second reading and writes the file. `CHECK_ONCE=1` leaves the second reading out.
A producer that orders those steps itself calls `write_listed_check`. A Python check calls
`hosts/lib/host_lib.py:write_check_textfile`. All of these read the check's deadline from the
installed check list, and write nothing for a check the list does not hold. A check that no host
package lists calls the library's `write_check_textfile` with its own deadline.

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

One `HostCheckOverdue` rule covers every host. It compares each check's timestamp with the
`homelab_check_deadline_seconds` the check declares, so it covers a producer that no component
lists. It cannot see a file that is gone, because only a check's name says which series should
exist. It skips every check a host package lists, which `CheckNotReporting` pages, and
`claude-triage-poll`, `ghcr-mirror-pull` and `iscsi-sessions`, which have a `NotReporting` rule of
their own. It therefore pages only a check nothing else watches.

`SystemdUnitsFailed` covers the other gap, a failed unit with no verdict of its own:
host-maintenance's `systemd-units` check counts every failed system unit on each host every 5
minutes, and starts a failed job once more when a repeat is safe. It fires once per failed unit.

It is the one report of most failed host jobs, because they name no `OnFailure=` hook. A message
arrives after about 25 minutes and repeats daily while the unit stays failed. A job that
repairs itself posts nothing.

A job that serves only Claude's own tools, such as the docs refresh or the Claude update, posts only
when it is failed and was also failed 25 hours earlier, so its next daily run failed too. The rule
compares two readings because the job's own runs would restart a 25-hour `for:`. `OtelSweepWatchFailed`
and `OtelSavingsRollupFailed` do the same. The rule names the jobs one by one, and a job that checks
security is not among them
(`tests/services/alertmanager/test_alertmanager_routing.py::test_each_claude_job_that_waits_a_day_is_shipped_and_no_security_job_waits`).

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
(`tests/services/alertmanager/test_alertmanager_inhibits.py`).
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
- When two checks share a timer, one entry holds the schedule and the other reads it. The other
  also reads the deadline, unless it writes its own, as a check does that a run may leave
  unwritten.

A producer reads the deadline from the installed list when it runs, so no packaged file holds it.
A timer reads its schedule as `checks["<check>"].on_calendar` or `.every`, and the renderer writes
the whole timer when the component ships no file for it. The render fails when the timer does not
hold the entry's schedule, or when the producer does not name the check or passes a deadline of its
own.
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

- `systemd-units`: `SystemdUnitsFailed` fires once per failed unit and holds 10 minutes, or a day
  for a job that serves only Claude's own tools.
- `longhorn-backup-health`: `LonghornBackupHealthFailed` fires once per class of problem, and
  `LonghornRestoreTestFailed` once per volume that failed its restore test and the retry.
- `wired-gateway`: `WiredGatewayUnreachable` holds 3 minutes and yields to a link that is down.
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

- `homelab-updater-poll` (every host) only shortens the wait for a published package.
  `homelab-updater.timer` still runs, daily on daniel-pi0 and every 5 minutes on the other hosts,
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
- `homelab-claude-agent-browser` (daniel-box) converges the homelab-ui
  toolchain. A stopped timer leaves the last installed toolchain in place, and the next run
  catches up on a pin bump.
- `homelab-claude-rc-restart` (daniel-box) is a weekly `try-restart` that
  adopts an update. A miss only delays the update, and a deadline would page from the
  install until the first run.
- `homelab-kernel-upgrade` (daniel-pi0) installs kernel packages before the Sunday reboot.
  A missed Sunday leaves the kernel one week older. A hand stop lasts until the next package
  install, and `hosts/lib/tests/host_baselines/test_pi_kernel_window.py` holds the enable link.

## Scrape-target rules

`ScrapeTargetDown` and `ScrapeTargetFlapping` each take their `service` from
`homelab:scrape_job_service:info`. `ScrapeTargetFlapping` reads every target, and pages one that
failed more than 30% of its scrapes over 30 minutes and went down at least twice, with no
11-minute window of the 30 failing every scrape. That is the flapping case the per-series
10-minute hold never fires on.
`tests/services/alert_rules/test_scrape_target_rule_jobs.py` holds the two alerts to one mute and
one service join.

`ScrapeTargetDown` skips a failed scrape that another alert pages as a critical, so one outage
pages once:

- the jobs `flux`, `autofix-bridge` and `monitor-bridge`, which `FluxControllerDown`,
  `AutofixBridgeDown` and `MonitorBridgeDown` page;
- the jobs `blackbox-ingress` and `blackbox-extra` while every `blackbox-ingress` target fails,
  which `BlackboxExporterDown` pages. A `blackbox-extra` outage with the ingress targets
  answering still fires.

A new job with a critical of its own needs its name in that expression, or it posts twice.
