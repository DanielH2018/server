# Healthchecks.io Missed-Run Alerts

Healthchecks.io is an off-site service that alerts when a heartbeat stops arriving. It covers what
Alertmanager cannot: Alertmanager and the checks it pages run on the cluster, so a cluster or WAN
outage silences the alarm together with the failure. It does not replace Alertmanager. It is a
second destination for the few jobs whose silence matters.

When a check here goes down, you get an email from Healthchecks.io. Find the slug in the table
under *What is wired* to see which job sends it. A `/fail` ping means the job ran and reported a
fault: read that job's log. Silence means the job, the host or the link did not reach
Healthchecks.io. monitor-bridge also pages `HealthchecksConsoleDrifted` when a console setting
differs from this page or a check is paused (*The console drifts* below).

## What is wired

| Check slug | Source | Pings `/fail` when |
|---|---|---|
| `longhorn-backup-health` | `hosts/components/k3s-host-checks/templates/longhorn-backup-health.sh.j2` | a backup target is missing or was unavailable at Longhorn's last read of it, a backup ended in an error, a volume in a backup tier has no recent copy or no volume is in a tier, the restore drill is overdue, misses a volume or has failed one twice, k3s's newest S3 etcd snapshot is stale, missing or disarmed, or a cluster read fails |
| `daniel-box-disk-health` | `hosts/components/k3s-host-checks/templates/disk-health.sh.j2` | `/` over the headroom threshold, or `df` fails |
| `etcd-snapshot-offbox` | `hosts/components/k3s-host-checks/templates/etcd-token-drift.sh.j2` | the cluster token changed since the off-box copy was stamped, or the token or its stamp cannot be read |
| `alertmanager-watchdog` | the `healthchecks` receiver in `k8s/roles/observability/templates/config/alertmanager.yml.j2`, fed by the `Watchdog` rule in `k8s/roles/observability/files/rules/alerting-meta.yaml` | never: Alertmanager sends no resolved notification, and silence is the failure (see *Alertmanager's watcher* below) |
| `weekly-reboot-<host>` | `homelab-reboot.timer` (the `host-maintenance` component), one slug per host | never: it pings before the reboot, and silence means the restart did not run: the host was off at its slot, NTP had not synchronized its clock, or the last reconcile failed its validation |
| `airflow-warehouse-fresh` | Airflow's `warehouse_freshness` DAG (`k8s/roles/airflow/files/dags/homelab_warehouse/freshness.py`) | a warehouse DAG's check has not passed for yesterday on four reads over 15 minutes; the ping's body names each one |

The cron behind each slug, read from the variables that set it:

<!-- Generated from the variables its header names; edit those. -->
--8<-- "assets/generated/fragments/deadman-cadences.md"

Cadences use the host's clock, and daniel-box runs **UTC**, not the `America/Chicago` the containers
use. A check created in Chicago time drifts 5 to 6 hours from the cron that feeds it and fires false
alarms.

## Period and grace — the console settings

These live only in the Healthchecks.io console, and nothing in this repo can set them. Set them to
match this table. monitor-bridge's `healthchecks_drift` check compares the console against it every
day.

The period or expression comes from the cron in the table above. A `*/10` minute cron is a Simple
check with a 10-minute period. An `every <N>s` row is a Simple check too, but its sender is not a
cron: its period is the slug's own `timeout`, which must stay above N so that one late send cannot
page. Every other slug is a Cron check carrying its expression in UTC, the timezone every sender
runs in.

--8<-- "assets/generated/fragments/deadman-graces.md"

**The 20-minute grace on the 10-minute checks is derived.** Their crons skip their first run after a
boot (`boot_grace_active` in `homelab-check-lib.sh`, sized by `k3s_health_cron_boot_grace_s`), so the
widest normal gap between two pings is two periods, 20 minutes. At 30 minutes a dead cron would go
unnoticed through three slots.

`daniel-box-disk-health` runs 25 minutes, above that floor. The extra 5 minutes delay detection of a
silent host by the same amount. The operator kept it on 2026-09-25.

The boot grace itself stays under 600 seconds. A boot grace longer than the cron interval could skip
two slots, widening the normal gap to 30 minutes and making this table wrong.
`hosts/tests/host_checks/test_health_cron_boot_grace.py` enforces the relation.

**A `/fail` ping ignores grace.** Grace bounds silence. A `/fail` is an explicit failure report and
alerts on arrival. That is why post-boot noise is fixed by skipping a run, not by a wider grace.

## Watching the spine itself

The job checks answer "did this job run and succeed." `alertmanager-watchdog` watches the pager
itself. A cluster outage is caught off-site, because the pinging scripts go silent with it.

### A failed check runs again before it pings

A check that pings `/fail` calls `recheck_if_down` first, itself or through `finish_check`
(`homelab-check-lib.sh`), so one bad reading
pings nothing and a lasting fault pings about a minute later. The
[alert plane rules](alert-plane-rules.md) list every kind of second reading.

### The first run after a boot is skipped

A cron that fires seconds after a boot runs against a cluster whose pods have not started, and its
`/fail` would page on every restart. So the script calls `boot_grace_active` and exits 0 while the
host's uptime is under `k3s_health_cron_boot_grace_s`. The guard **fails open**: an unreadable
`/proc/uptime` runs the check, so a guard that cannot read the clock never silences the check.

It covers the `*/10` crons. For a daily cron a skipped slot is a skipped day, which is a worse trade,
and their graces of an hour or more already tolerate a late run.

What it does not cover: Alertmanager accepting an alert while failing to deliver it.
`AlertmanagerNotificationsFailing` and `DiscordDeliveryFailing` watch the Discord leg from inside the
cluster, and the email that the critical receivers send is the second channel. An Alertmanager that accepts an alert and
then drops it still reads green here.

### Alertmanager's watcher

Prometheus evaluates an always-firing `Watchdog` rule, and Alertmanager routes it to
`alertmanager-watchdog` every `observability_alertmanager_watchdog_repeat_seconds` (60 seconds). The
route comes first and takes no mute interval, so no maintenance window silences it. The pings stop
when Alertmanager is down, when Prometheus stops evaluating rules or sending alerts, or when the
receiver breaks, and the check pages by silence. A ping that Healthchecks.io refuses also counts in
`alertmanager_notifications_failed_total`, so `AlertmanagerNotificationsFailing` pages it through
Discord and email. That alert leaves out a `webhook` send with reason `other`, such as a ping lost
to a short internet dropout. A lasting one reaches the operator as the check's own silence alert.

The receiver sets `send_resolved: false`. When the Watchdog stops arriving, Alertmanager resolves it
after `resolve_timeout`, and a resolved notification would count as a ping and hide the outage.

The check is Simple, with a 10-minute period and a 20-minute grace, so a down Alertmanager pages up
to 30 minutes in. A shorter check would page on most weekly reboots, where the gap between pings is
about 15 minutes. The operator accepted the 30 minutes on 2026-10-12.

### When Alertmanager fails to start: a corrupt state file

Alertmanager keeps two state files on the `alertmanager-data` claim: `nflog`, the log of
notifications it already sent, and `silences`. When the claim's Longhorn volume faults, writes to
`/alertmanager` fail with `input/output error`, and either file can be left corrupt. After the volume
is salvaged, Alertmanager exits at startup and the pod crash-loops. The log names the file:

- `error creating notification log: invalid state` means `nflog` is corrupt.
- `error creating silence: invalid state` means `silences` is corrupt.

Alertmanager stops at the first corrupt file, so a fix that deletes only that one meets the second
error on the next start. Delete both files in one pass. Losing `nflog` costs at most one repeat of
each notification for an alert still firing. Losing `silences` loses every silence, but a corrupt file
has already lost them, so recreate any you still need in Karma.

These steps write to the cluster, so they need the admin kubeconfig. The session's kubeconfig is the
read-only `homelab-readonly` ServiceAccount, which refuses the patch and the scale.
`/etc/rancher/k3s/k3s.yaml` is readable by root only, so each command runs under `sudo`.

1. To stop Flux from scaling Alertmanager back up while you work, set the promotion hold and suspend
   the tag, by steps 1 and 2 of
   [Stopping one service](../../deploy/flux-deploy-plane.md#stopping-one-service-flux_suspend):

    ```bash
    gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server
    ```

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization observability --type merge \
      --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
    ```

1. Scale Alertmanager to zero:

    ```bash
    sudo k3s kubectl -n observability scale deploy/alertmanager --replicas=0
    ```

1. Wait for the volume to read `detached` in the Longhorn UI. The claim is ReadWriteOnce,
   so the next pod cannot mount it until then.
1. Delete both state files and their temporary copies from a one-off pod:

    ```bash
    sudo k3s kubectl -n observability run am-state-fix --rm -it --restart=Never \
      --image=busybox:1.37 \
      --overrides='{"spec":{"containers":[{"name":"fix","image":"busybox:1.37","command":["sh","-c","rm -f /alertmanager/nflog /alertmanager/nflog.* /alertmanager/silences /alertmanager/silences.*; ls -la /alertmanager"],"volumeMounts":[{"name":"d","mountPath":"/alertmanager"}]}],"volumes":[{"name":"d","persistentVolumeClaim":{"claimName":"alertmanager-data"}}]}}'
    ```

1. Scale Alertmanager back up, then resume the Kustomization:

    ```bash
    sudo k3s kubectl -n observability scale deploy/alertmanager --replicas=1
    ```

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization observability --type merge \
      --field-manager=homelab-operator -p '{"spec":{"suspend":false}}'
    ```

1. Clear the hold, after you read
   [Before you clear `DEPLOY_HOLD`](../../recovery/break-glass.md#before-you-clear-deploy_hold-or-resume-a-suspended-tag):

    ```bash
    gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
    ```

The pod is healthy once its log reads `Listening on` for port 9093 and it stays Running.
`alertmanager-watchdog` resumes at the next Watchdog ping.

## What leaves the house

Healthchecks.io stores the ping body (first 100 kB per ping), so the body is what gets disclosed.
Some checks send a generic string instead of their full message, because theirs name internal
infrastructure, and some send no body at all:

| Check | Body sent off-site | Why |
|---|---|---|
| `longhorn-backup-health` | full message | Names namespaces/PVCs, and the backup-target condition can carry the B2 bucket. **Kept deliberately**, because this detail is what makes a 3 AM page actionable. Drop the `--data-raw` argument to send status only. |
| `daniel-box-disk-health` | full message | A disk percentage. Nothing to withhold. |
| `etcd-snapshot-offbox` | none | Status only. Its failure message names the token's hash prefix and the stamp's path, so nothing about it goes off-site. The detail is in the journal, under `etcd-snapshot-offbox`. |
| `alertmanager-watchdog` | `{"status": "firing"}` | The receiver's `payload` carries the alert's status alone, so no label, annotation or URL goes off-site. |
| `weekly-reboot-<host>` | none | Status only. The ping discards curl's output, and the cron sends no body. |

The withheld detail stays on the LAN, in the check's local log.

## The ping key

The checks use a **ping key** (Settings → Ping key), not an API key. It is write-only: it cannot read
check state, list checks or manage anything. Leaking it discloses no data, but it lets someone hold
your checks green, which suppresses the alerts. That is why it is not inlined into the heartbeat
scripts.

The checks' scripts are `0755`, so anything inlined in them is readable by every local account on
daniel-box. Each unit takes the key as the credential `healthchecks_ping_key`, which only that unit's
process can read.

The `host-maintenance` component ships the weekly reboot to every host. Its unit takes the key as the
credential `healthchecks_ping_key` through `ImportCredential=`. A host without the key still reboots:
the unit starts without the credential, and the script's `-r` guard skips the ping.

## Adding a check

One project ping key covers every check, so a new slug needs no new secret.

1. **Create the check by hand** in the Healthchecks.io console with the slug and the period and
   grace from the table above. Never let the ping URL auto-provision it: a typo'd slug becomes a
   second, unwatched check that reads green forever because something pings it.
   `tests/services/monitor_bridge/test_healthchecks_pings.py` fails the build if a call site adds the
   auto-provisioning parameter.
2. **Match the schedule type to the job.** A cron-driven job takes the console's **Cron** type
   with the same expression and timezone, so the two cannot drift. An interval job takes Simple.
   A check whose period disagrees with its cron fires false alarms, and false alarms get ignored.
3. **Size the grace to the slowest legitimate run.** `etcd-snapshot-offbox` allows an hour for
   a late cron fire: the run pings after its three checks, which take under a minute.
4. **Add the slug to the table, the fragment's cron variable and
   `monitor_bridge_healthchecks_expected` in the same PR**, as *The console drifts* below says.
5. **Turn on the project's email integration for the check**, as *How it reaches the operator*
   below says.

## How it reaches the operator

Healthchecks.io alerts by **email only**, by operator decision on 2026-12-23. The mail leaves from
Healthchecks.io's own servers, so it does not depend on Alertmanager, the cluster or the WAN link.

The integration lives only in the console, and the read-only API key cannot list it, so no check here
verifies it. On 2026-12-18 `alertmanager-watchdog` went down and its email arrived two seconds later.

### The console drifts, and monitor-bridge checks it

Nothing in the repo can set the console values, so monitor-bridge reads them.
`checks/healthchecks.py` calls `GET /api/v3/checks/` with `healthchecks_api_read_only_key` and
compares every slug above against `monitor_bridge_healthchecks_expected`. It checks the schedule
type, the Simple period or the Cron expression and timezone, and the grace. A difference, a missing
slug or a paused check turns the check down, `HealthchecksConsoleDrifted` pages, and the check's
message names the slug and field. To fix it, correct the console, or resume the paused check. A clean
read is cached for a day, and a red one is read again every five minutes, so the alert clears one
cycle after the fix.

A check that has never been pinged reads `new`. The check stays up, because the API gives no
creation date that would say whether its first ping is overdue. monitor-bridge's log names it:
`kubectl -n homelab logs deploy/monitor-bridge | grep 'never pinged'`.

That expectation list is a literal in monitor-bridge's defaults.
`tests/services/monitor_bridge/test_monitor_bridge_healthchecks_expected.py` holds it to the cron
variables in the fragment above and to the period-and-grace table on this page. To change a cron or a
grace, change the variable, this table and the list in the same PR.

## Verifying

The `/10`-minute checks report within ten minutes of the deploy. To force the daily ones:

```bash
sudo systemctl start homelab-etcd-token-drift.service   # the daily etcd check; the ping carries the token verdict
```

A failed ping is logged locally, on the job's stderr in its unit's journal, and nowhere else. A ping
that cannot leave the house is what Healthchecks.io catches by silence.

## What is deliberately not wired

- **Longhorn's `daily-backup` / `weekly-backup-d*` CronJobs.** Longhorn generates them from its
  RecurringJob CRDs, so there is no command to append to. `longhorn-backup-health` covers the same
  ground better: it asserts backup freshness and coverage rather than that a job ran.
- **The other host checks.** The free tier allows 20 checks, so the limit is not the reason. An
  off-site check earns its place only where silence is both invisible and consequential. The rest
  would mostly repeat what Alertmanager already reports whenever the cluster is up.

## Why it works this way

- **2026-08-30.** A cron fired 12 seconds after daniel-box booted and sent `/fail` for an outage
  that ended five minutes later. The first run after a boot is skipped because of it.
- **2026-09-09.** daniel-box was down for over six hours with no network carrier. Only the off-site
  checks recorded it as it happened, within 24 to 29 minutes of power-off: each went down at its
  last ping plus period plus grace. The read-only key cannot show whether the emails arrived.
- **2026-09-25.** Two console settings had drifted from their crons, one paging daily and one hiding
  a silent script. monitor-bridge compares the console since then.
