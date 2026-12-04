# Healthchecks.io — the off-premises dead-man's switch

Every heartbeat in this homelab writes a verdict that Prometheus reads and Alertmanager pages.
Both run on the cluster those heartbeats watch. A cluster or WAN outage therefore silences the
verdict *and* the alert waiting for it: the failure and the alarm share a failure domain, and
nothing alerts.

Healthchecks.io closes exactly that hole. It is off-site, and it alerts on **silence** —
the one signal an on-prem monitor structurally cannot produce. It does not replace Alertmanager;
it is a second destination for the handful of jobs whose silence actually matters.

## What is wired

| Check slug | Source | Pings `/fail` when |
|---|---|---|
| `longhorn-backup-health` | `hosts/components/k3s-host-checks/templates/longhorn-backup-health.sh.j2` | target unavailable, backups stale/missing/errored, the daily count exceeds the B2 budget, or k3s's newest S3 etcd snapshot is stale, missing or disarmed |
| `daniel-box-disk-health` | `hosts/components/k3s-host-checks/templates/disk-health.sh.j2` | `/` over the headroom threshold, or `df` fails |
| `etcd-snapshot-offbox` | `hosts/components/k3s-host-checks/templates/etcd-token-drift.sh.j2` | the cluster token changed since the off-box copy was stamped, or the token or its stamp cannot be read |
| `pi-peer-backup` | `k8s/roles/pi-peer-backup/files/pull-pi-peers.sh` | rsync failed, or fewer than 2 peer files landed |
| `registry-gc` | `hosts/components/registry-gc/templates/registry-gc.sh.j2` | a mirror's GC job exceeded its deadline, a mirror pod would not terminate, the job manifest failed to apply, the Deployment did not come back afterwards, the keep set could not be built, or another run held the lock |
| `alertmanager-watchdog` | the `healthchecks` receiver in `k8s/roles/observability/templates/alertmanager-secret.yaml.j2`, fed by the `Watchdog` rule in `k8s/roles/observability/files/rules/alerting-meta.yaml` | never: Alertmanager sends no resolved notification, and silence is the failure — see *Alertmanager's watcher* below |
| `weekly-reboot-<host>` | the `Weekly system restart` cron in `hosts/components/host-maintenance/component.yml`, one slug per host | never: it pings before the reboot, and silence means the cron did not run |
| `<host>-docker-prune` | `homelab-docker-prune.timer` (the `pi-docker` component), one slug per host whose package lists it: daniel-pi | never: it pings only after the prune succeeds, and silence is the failure |
| `airflow-warehouse-fresh` | Airflow's `warehouse_freshness` DAG (`k8s/roles/airflow/files/dags/homelab_warehouse/freshness.py`) | a warehouse DAG's check has not passed for yesterday; the ping's body names each one |
| `<host>-worktree-sweep` | `homelab-worktree-sweep.timer` (the `worktree-sweep` component), one slug per host whose package lists it: daniel-box and daniel-server | the worktree pruner exits non-zero: it pings the exit-status endpoint `/<rc>`, so a failed removal or branch deletion fails the check |

The cron behind each slug, read from the variables that set it:

<!-- Generated from the variables its header names; edit those. -->
--8<-- "assets/generated/fragments/deadman-cadences.md"

Cadences are the host's clock, and daniel-box runs **UTC** — not the `America/Chicago` the
containers use. A check created in Chicago time drifts 5-6 hours from the cron that feeds it
and fires false alarms.

## Period and grace — the console settings

These live only in the Healthchecks.io console; nothing in this repo can set them. Until
2026-08-30 only three of the seven were written down anywhere, so the other four could not be
verified against their crons at all. Set them to match this table. monitor-bridge's
`healthchecks_drift` check compares the console against it every day (see *The
console drifts* below).

The period or expression comes from the cron in the table above. A `*/10` minute cron is a
Simple check with a 10-minute period. An `every <N>s` row is a Simple check too, but its sender
is not a cron: its period is the slug's own `timeout`, which must stay above N so that one late
send cannot page. Every other slug is a Cron check carrying its expression in the timezone its
cron runs in. That is UTC for every host cron, and `America/Chicago` for
`pi-peer-backup` alone: it is a k8s CronJob whose manifest sets `timeZone: {{ tz }}`
(`k8s/roles/pi-peer-backup/templates/cronjob.yaml.j2`), so its console check carries
`0 23 * * *` in `America/Chicago`. The timezone field is load-bearing: a UTC expression
matches the CronJob for one DST offset only, and drifts an hour at the next change. The
CronJob moved from `30 23` to `0 23` on 2026-09-21, off the weekly Longhorn shard's slot. The
console kept `30 23` until 2026-09-25 (#2563). Each ping then landed 30 minutes before its
slot, so the check went DOWN at 06:30 UTC every day. The console was reconciled to the table
below on 2026-09-25.

--8<-- "assets/generated/fragments/deadman-graces.md"

**The 20-minute grace on the 10-minute checks is derived, not chosen.** Their crons skip
their first run after a boot — `boot_grace_active` in `homelab-check-lib.sh`, sized by
`k3s_health_cron_boot_grace_s` — so the widest legitimate gap between two pings is *two* periods,
20 minutes, not one. The grace has to cover that gap, so 20 minutes is the floor. At 30 minutes
a genuinely dead cron would sit undetected through three slots.

`daniel-box-disk-health` runs 25 minutes, above the floor. The extra 5 minutes delay detection
of a silent host by the same amount; the 2026-09-09 record below shows the cost. The operator
kept it at the 2026-09-25 reconciliation.

That bound is what keeps the boot grace itself under 600 seconds. A boot grace longer than the
cron interval could skip two consecutive slots, widening the legitimate gap to 30 minutes and
making this table wrong. `hosts/tests/host_checks/test_health_cron_boot_grace.py` enforces the relation
rather than either number.

**A `/fail` ping ignores all of this.** Grace bounds *silence*; a `/fail` is an explicit failure
report and alerts on arrival. That is why the fix for post-boot noise is a skipped run rather
than a wider grace — see the boot-grace note under *Watching the spine itself*.

## Watching the spine itself

The job checks above all answer "did this job run and succeed." `alertmanager-watchdog` watches
the pager itself (*Alertmanager's watcher* below). A *cluster* outage is caught off-site, because
the pinging scripts go silent with it.

**HISTORY —** M6 batch B1 replaced the `uptime-kuma-alive` check with the `KumaDown`
rule, and M6's C-1a deleted that rule. `longhorn-backup-health.sh` used to carry its Kuma push's
exit status to that slug, and the script no longer pushes or pings it.

### The first run after a boot is skipped

The slug this script feeds pages on a `/fail`, and a `/fail` alerts immediately whatever the
grace says. So a cron firing seconds after a boot — against a cluster whose pods have not
started — pages every time the host restarts, and no console setting can prevent it.

That is the 2026-08-30 restart, exactly: daniel-box came up at 07:39:48, this cron ran at
07:40:00, and the last pod reached Ready at 07:45:06. Both `longhorn-backup-health` and
`uptime-kuma-alive` (retired since) sent `/fail` at 07:40 for an outage that ended five minutes
later.

The script now calls `boot_grace_active` and exits 0 while the host's uptime is under
`k3s_health_cron_boot_grace_s`, so the first slot is skipped and the second reports honestly.
The guard **fails open**: an unreadable `/proc/uptime` runs the check, because a guard that
cannot read the clock must not silence the dead-man indefinitely.

It covers the `*/10` crons. For a daily cron a skipped slot is a skipped day, which is a worse
trade than the rare boot landing inside its one-minute window, and their graces of an hour or
more already tolerate a late run.

What it does not cover: Alertmanager accepting an alert while failing to *deliver* it.
`AlertmanagerNotificationsFailing` and `DiscordDeliveryFailing` watch the Discord leg from inside
the cluster, and the `email` receiver is the second channel. An Alertmanager that accepts an alert
and then drops it still reads green here.

### Alertmanager's watcher

`alertmanager-watchdog` watches Alertmanager. Prometheus
evaluates an always-firing `Watchdog` rule, and Alertmanager routes it to this check every
`observability_alertmanager_watchdog_repeat_seconds` (60 seconds). The route comes first and
takes no mute interval, so no maintenance window silences it. The pings stop when Alertmanager
is down, when Prometheus stops evaluating rules or sending alerts, or when the receiver breaks,
and the check pages by silence. A ping that Healthchecks.io refuses also counts in
`alertmanager_notifications_failed_total`, so `AlertmanagerNotificationsFailing` pages it through
Discord and email.

The receiver sets `send_resolved: false`. When the Watchdog stops arriving, Alertmanager
resolves it after `resolve_timeout`, and a resolved notification would count as a ping and hide
the outage.

The check is Simple, with a 10-minute period and a 20-minute grace, so
a down Alertmanager pages up to 30 minutes in. A shorter check would page on most weekly
reboots: the gap between the last ping before the reboot and the first after it is about 15
minutes. The operator accepted the 30 minutes on 2026-10-12
([#4693](https://github.com/DanielH2018/server/issues/4693)). The
[M1 slice plan](../../archive/monitoring/m1-alertmanager.md) has the sizing.

### When Alertmanager fails to start: a corrupt state file

Alertmanager keeps two state files on the `alertmanager-data` claim: `nflog`, the log of
notifications it already sent, and `silences`. When the claim's Longhorn volume faults,
writes to `/alertmanager` fail with `input/output error`, and either file can be left
corrupt. After the volume is salvaged, Alertmanager exits at startup and the pod
crash-loops. The log names the file:

- `error creating notification log: invalid state` means `nflog` is corrupt.
- `error creating silence: invalid state` means `silences` is corrupt.

Alertmanager stops at the first corrupt file, so a fix that deletes only that one meets
the second error on the next start. Delete both files in one pass. Losing `nflog` costs at
most one repeat of each notification for an alert still firing. Losing `silences` loses
every silence, but a corrupt file has already lost them, so recreate any you still need in
Karma.

These steps write to the cluster, so they need the admin kubeconfig. The session's
kubeconfig is the read-only `homelab-readonly` ServiceAccount, which refuses the patch and
the scale. `/etc/rancher/k3s/k3s.yaml` is readable by root only, and `sudo flux` fails with
`command not found` because `flux` is not on sudo's `PATH`, so call it by its full path.

1. To stop Flux from scaling Alertmanager back up while you work, suspend its
   Kustomization:

    ```bash
    sudo "$(command -v flux)" --kubeconfig /etc/rancher/k3s/k3s.yaml \
      suspend kustomization observability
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
    sudo "$(command -v flux)" --kubeconfig /etc/rancher/k3s/k3s.yaml \
      resume kustomization observability
    ```

The pod is healthy once its log reads `Listening on` for port 9093 and it stays Running.
`alertmanager-watchdog` resumes at the next Watchdog ping.

## What leaves the house

Healthchecks.io stores the ping body (first 100 kB per ping), so the body is the disclosure
surface. Some checks send a generic string instead of their full message, because theirs name
internal infrastructure, and some send no body at all:

| Check | Body sent off-site | Why |
|---|---|---|
| `longhorn-backup-health` | full message | Names namespaces/PVCs, and the backup-target condition can carry the B2 bucket. **Kept deliberately** — this is the one whose detail makes a 3 AM page actionable. Drop the `--data-raw` argument to send status only. |
| `daniel-box-disk-health` | full message | A disk percentage. Nothing to withhold. |
| `etcd-snapshot-offbox` | none | Status only. Its failure message names the token's hash prefix and the stamp's path, so nothing about it goes off-site. The detail is in the journal, under `etcd-snapshot-offbox`. |
| `pi-peer-backup` | generic | An rsync failure echoes `PI_SRC`, which carries the Pi's LAN IP and ssh user. |
| `registry-gc` | full message | A revision and blob count, or a failure naming the cluster namespace and the `ghcr-mirror` Deployment. Low value to an outsider and it is what makes the failure actionable. |
| `alertmanager-watchdog` | `{"status": "firing"}` | The receiver's `payload` carries the alert's status alone, so no label, annotation or URL goes off-site. |
| `weekly-reboot-<host>`, `<host>-docker-prune` | none | Status only. The ping discards curl's output, and the cron sends no body. |

The withheld detail stays on the LAN, in the check's local log. The off-site copy only has to carry *that*
something is wrong; the diagnosis is available as soon as you can reach the house.

## The ping key

A **ping key** (Settings → Ping key), not an API key. It is write-only: it cannot read check
state, list checks, or manage anything. Leaking it therefore does not disclose data — it lets
someone hold your checks green, suppressing the alerts this mechanism exists to deliver. That
is why it is not inlined into the heartbeat scripts.

The checks' scripts are `0755`, so anything inlined in them is readable by every local account
on daniel-box. The ping key spoofs every check in the project, so each unit takes it as the
credential `healthchecks_ping_key`, which only that unit's process can read.

`registry-gc.sh` is `0700 root:root` and reads the key from its unit's
`healthchecks_ping_key` credential instead. Its unit uses `ImportCredential=`, so a missing key
skips the ping and the collection still runs.

For `pi-peer-backup` the URL is a key in the existing k8s Secret, not a file on a host.

The `host-maintenance` component ships the weekly reboot to all three hosts and the Docker prune to the Pi. Each unit takes the key as the credential `healthchecks_ping_key` through `ImportCredential=`, as registry-gc's unit does. A host without the key still reboots and prunes: the unit starts without the credential, and each script's `-r` guard skips the ping.

**HISTORY — the shared ping file.** `initial_setup` wrote one ping file on every host, with the same content, mode and owner as the k3s role's task, because its two pinging crons ran on hosts the k3s role did not write it on (#2806). H7.55b deleted both roles, and the host package removes the file from the Pi and daniel-server.

Both crons also pinged the self-hosted Healthchecks on their old UUIDs until it retired (#2806), so neither the old checks nor the new ones went silent during the move.

## Adding a check

The wiring is live: `healthchecks_ping_key` is set, and every call site pings. A new slug needs
these steps, and no new secret, because one project ping key covers every check.

1. **Create the check by hand** in the Healthchecks.io console with the slug and the period and
   grace from the table above. Never let the ping URL auto-provision it: a typo'd slug becomes a
   second, unwatched check that reads green forever because something pings it.
   `tests/services/monitor_bridge/test_healthchecks_pings.py` fails the build if a call site adds the
   auto-provisioning parameter.
2. **Match the schedule type to the job.** A cron-driven job takes the console's **Cron** type
   with the same expression and timezone, so the two cannot drift. An interval job takes Simple.
   A check whose period disagrees with its cron fires false alarms, and false alarms get ignored.
3. **Size the grace to the slowest legitimate run.** `registry-gc` allows two hours because it
   collects two stores one after the other. Each phase is bounded by a 20-minute Job deadline,
   120 s for its pod to terminate, 120 s for an unfinished Job's delete, 180 s for the rollout
   back up and its warm budget (30 minutes, then 15). The worst case is about 6000 s, and
   `tests/services/registry_gc/test_registry_gc_watchers_cover_the_worst_run.py` derives it. `etcd-snapshot-offbox` allows an hour for a late cron fire: the token comparison itself takes
   under a second.
4. **Add the slug to the table, the fragment's cron variable and
   `monitor_bridge_healthchecks_expected` in the same PR**, as *The console drifts* below says.
5. **Point the check at Discord**, the same webhook the rest of the homelab alerts to.


## What it recorded on 2026-09-09

The one time the whole cluster was down for hours, this path is the only one that recorded
the outage as it happened. daniel-box powered off at 13:55:46 UTC and came back with no
carrier on `eno1`; k3s crash-looped until the link returned at 20:10:39 (#1804, #1918).
Kuma ran on that cluster and recorded only the 20:14→21:49 recovery. The flips below are the record
the Healthchecks.io API returns, read with `healthchecks_api_read_only_key`:

| Check slug | Down | Up | Detection after power-off |
|---|---|---|---|
| `uptime-kuma-alive` (retired in M6 batch B1) | 14:20:04 UTC | 20:20:07 UTC | 24 min |
| `daniel-box-disk-health` | 14:25:02 UTC | 20:20:03 UTC | 29 min |
| `longhorn-backup-health` | 14:25:03 UTC | 20:20:06 UTC | 29 min |

Each down flip is the last ping (13:50) plus the 10-minute period plus the check's grace, to
the second: 1200 s for `uptime-kuma-alive`, 1500 s for the other two. The four daily checks
recorded no flip, as expected — none had a slot inside the window. The up flips are the
first `*/10` run after the link returned; the boot grace did not apply, the host having been
up for five hours.

What that record does not show is delivery. The read-only key cannot list a project's
channels (`/api/v3/channels/` answers `401`), so whether the 14:20 flip reached Discord is
readable only in the console or in the Discord channel itself. **The flip is the control**:
a control-plane host with no link is detected off-site within one grace, and the question
the incident left open — "did anything external notice" — is answered yes, within 24 minutes.

The 25-minute grace on the other two cost five minutes of detection.

### The console drifts, and monitor-bridge checks it

On 2026-09-25 two console settings had drifted from the crons feeding them and broke their checks
(#2563): `pi-peer-backup` kept a stale cron and went DOWN every day although every run succeeded,
and `longhorn-backup-health` carried a Cron schedule that hid a silent script behind its `*/10`
pings. The operator corrected both the same day.

Nothing in the repo can set these values. Since #2566, monitor-bridge reads them.
`checks/healthchecks.py` calls `GET /api/v3/checks/` with `healthchecks_api_read_only_key` and
compares every slug above against `monitor_bridge_healthchecks_expected`. It checks the
schedule type, the Simple period or the Cron expression and timezone, and the grace. A
difference or a missing slug turns the check down, `HealthchecksConsoleDrifted` pages, and the
check's message names the slug and field. A clean read is cached for a day, and a red one is
re-read every five minutes, so the alert clears one cycle after the console is fixed.

That expectation list is a literal in monitor-bridge's defaults.
`tests/services/monitor_bridge/test_monitor_bridge_healthchecks_expected.py` holds it to the cron
variables in the fragment above and to the period-and-grace table on this page. To change a
cron or a grace, change the variable, this table and the list in the same PR.

## Verifying

The `/10`-minute checks report within ten minutes of the deploy. To force the daily ones:

```bash
sudo systemctl start homelab-etcd-token-drift.service   # compares the token with its stamp, changes nothing
sudo k3s kubectl -n homelab create job ppb-manual --from=cronjob/pi-peer-backup
sudo systemctl start homelab-registry-gc.service   # scales each mirror down for the duration — see below
```

Forcing `registry-gc` is not free: it takes the ghcr-mirror offline while the GC job runs, so
containerd pulls every ghcr.io image straight from GHCR until it scales back up, and a WAN
outage in that window leaves no source to pull them from. Run it with the WAN up, or wait for Sunday.

A failed ping is logged locally, on the job's stderr in its unit's journal, and nowhere else,
which is deliberate — a ping that cannot leave the house is precisely the case Healthchecks.io
catches by silence.

## What is deliberately not wired

- **HISTORY — `gitops-deploy.service`.** Its liveness was a `/var/lib/gitops-deploy/last_run`
  timestamp that monitor-bridge read, so it took no off-site ping. H7.53 deleted the deployer.
  `promote` and Flux apply k8s changes, and `land.sh` reports whether they settled.
- **Longhorn's `daily-backup` / `weekly-backup-d*` CronJobs** — generated by Longhorn from its
  RecurringJob CRDs, not rendered by this repo, so there is no command to append to.
  `longhorn-backup-health` covers the same ground and covers it better: it asserts backup
  *freshness and coverage* rather than that a job ran.
- **The other host checks.** Free-tier headroom is 20 checks, and the cadence table
  above lists the slugs in use; the limit is not the reason. An off-site check earns its slot only where the silence is both
  invisible and consequential, and adding the rest would mostly duplicate what Alertmanager already
  reports correctly whenever the cluster is up enough to have a problem worth reporting.
