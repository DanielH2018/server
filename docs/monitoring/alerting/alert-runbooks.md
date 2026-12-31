# Alert Runbooks

An alert's description says what to do first. Its section here says what the alert means, then the cases
the description leaves out. Each critical alert has a section here or a link to another page, and a warning
has one when its cases did not fit its description.

## Clear or mute an alert

- **An alert clears by itself** a few minutes after its cause is gone. Nothing has to be pressed.
- **A failed scheduled job clears after its next good run.** To run it at once, use
  `sudo systemctl start <unit>.service` on its host. Do not start the weekly restart, the paid Renovate
  agent or the etcd restore drill this way.
- **To mute an alert for a while,** open Karma at
  <span class="fqdn" data-host="karma.local">karma.local.&lt;domain&gt;</span> and press the bell on the
  alert. The silence ends at the time you set.

## The alert plane

### `AlertmanagerNotificationsFailing`

Alertmanager failed at least one send through one integration (Discord, email or the
Healthchecks.io `webhook` ping) in the last 30 minutes, for any reason but `rateLimited`. A
`webhook` send with reason `other` is not counted, because Healthchecks.io alerts on silence.

- Read `alertmanager_notifications_failed_total` by `reason` in Prometheus.
- Read the `alertmanager` pod's log in the `observability` namespace for the send error.

### `AlertmanagerNotificationsRateLimited`

An integration answered Alertmanager's sends as rate limited in every 4-minute window for 15
minutes. Alertmanager sends a group again at its next flush after a failed one, so a burst
during a large rollout that fails one group for up to six flushes delivers late and never
fires this alert. One that persists means
the resends are failing too.

- Read the `alertmanager` pod's log in the `observability` namespace for the receiver's answer.
- Look in Karma for an alert group that changes on every evaluation and so sends on every
  `group_interval`.

### `WarningUnresolved`

A warning has fired for 48 hours, so it pages as a critical. The `escalated_from` label names
the warning and `escalated_service` its service.

- Fix the warning itself: the Karma link in the notification lists it with its own
  description and runbook. This alert resolves when the warning does.
- A warning that holds by design takes the rule label `escalate: "false"`, which stops the
  escalation. Its rule then repeats daily instead of every 6 hours.
- To silence one escalation, match `escalated_from` in the silence.

Five warnings from the log store reach this alert too: `LokiSecurityLogSilent`,
`TftAssistantCrawlFailing`, `KarakeepTaggingFailing`, `ConfigarrSyncLoggedError` and
`CloudflareDdnsUpdateFailing`. The warning keeps posting beside the page, and its own description
says what to do. For a silent security log, the warning names the log and the host.

`CrowdsecRefreshFailing` has a `WarningUnresolved` rule of its own, in
`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`.

- That rule checks the warning's condition now and 12h, 24h, 36h and 48h ago.
- It resolves when the warning does. While it fires, Alertmanager holds the warning.
- To silence it, match `alertname="WarningUnresolved"` and `escalated_from`.

### `AutheliaRepeatedWrongCodes`

Authelia refused three or more second-factor attempts in an hour: a wrong one-time code or a
security key that did not verify. The second step comes after the password, so treat an attempt
that was not yours as a known password.

- Change your Authelia password. The portal offers no reset: follow *Authelia user passwords* in
  `docs/deploy/secret-rotation.md`.
- Read the lines in the log store: `{container="authelia"} |= "Unsuccessful"`. Each names the
  user and the client address.
- The alert clears an hour after the last refused attempt.

### `LokiRulerNotificationsFailing`

The `loki-homelab` ruler failed its sends to Alertmanager in the last 15 minutes, so no firing
log rule reaches anyone.

- Read the `loki-homelab` pod's log for `Error sending alerts`.
- Check the `alertmanager-callers` NetworkPolicy in the `observability` namespace. A policy
  that no longer admits the ruler's pod refuses every send.

### `CAdvisorCoverageShortfall`

The per-pod cAdvisor vector behind the CPU rule holds fewer than 20 pods, where the estate
holds about 70 to 100. The CPU rule reads green while it lasts, so CPU throttling goes
unreported.

- An empty vector is the healthy answer for an offender filter, so a thin vector says that the
  `kubernetes-cadvisor` job or a selector is broken, not that the cluster is quiet.
- Read the `kubernetes-cadvisor` targets on Prometheus. A down target is the job; all targets
  up with a thin vector points at the selector in the rule.

## monitor-bridge

`docs/monitoring/observability/monitor-bridge-internals.md` describes the exporter, and
`docs/monitoring/observability/monitor-bridge-checks.md` describes each check.

### `MonitorBridgeDown`

`up{job="monitor-bridge"}` has been 0 or missing for 10 minutes.

- Read the `monitor-bridge` pod's events and log in the `homelab` namespace.
- A missing series with a running pod means the `monitor-bridge` scrape job is gone from
  `prometheus.yml`.

### `BridgeCheckStale`

The scrape works, but the run loop is hung or skipping rows. Either a row's
`homelab_check_last_run_timestamp_seconds` has aged past its `homelab_check_deadline_seconds`,
or fewer rows export `homelab_check_success` than `homelab_check_rows` counts.

- Read the `monitor-bridge` pod's log in the `homelab` namespace. The summary names the stale
  checks.
- A pod restart clears a hung loop. A check that is skipped at every run needs its own fix.

### `WANUnreachable`

Both WAN probe providers failed from monitor-bridge for 10 minutes, so the house has no working
link or no DNS. One failed cycle, such as the first one after a reboot, does not page.

- Check the router and the modem first.
- Read the probe's errors: `kubectl -n homelab logs deploy/monitor-bridge | grep 'DOWN
  wan_reachable '`.
- The bridge skips the rows that need the internet while this fires, and they read up: Discord
  delivery, R2 headroom, Cloudflare IP drift, Healthchecks.io console drift and the domain
  registration read among them. They page after the WAN returns if they are still down.

### `DiscordDeliveryFailing`

One of the two Discord webhooks no longer resolves, or the Gmail SMTP backstop login failed.
One webhook is Alertmanager's. The other is the one the log calls `GitOps/Renovate`
(`discord_alert_webhook`), which carries promotion holds, Renovate reports, and the few host jobs
and Claude Code units that report a failure at once.

- Read which: `kubectl -n homelab logs deploy/monitor-bridge | grep 'DOWN discord '`.
- Rotate the named webhook in SOPS with the `add-secret` skill's flow, then let `promote`
  redeploy its consumer. A host gets the value through its package. For `discord_alert_webhook`,
  also set GitHub's `DEPLOY_DISCORD_WEBHOOK` copy by hand, as
  [Secret Rotation](../../deploy/secret-rotation.md) says.

### `DomainRegistrationExpiring`

The registry's RDAP record dates the domain's expiry 25 days out or less. Cloudflare's auto-renew
first runs about 30 days out, so it has not renewed the domain.

- Check the payment method and the auto-renew switch in the Cloudflare Registrar dashboard.
- Renew the domain at the registrar.
- A lapse takes down ACME renewal, every public route, the WireGuard endpoint name and the
  alert plane's own notifications.

## Drive health

`smartctl-exporter` reads each node's NVMe drive every 15 minutes, and these are the only alerts
on a failing drive.

### `DriveCriticalWarning`

The value is a bit field: 1 spare low, 2 temperature, 4 reliability degraded, 8 read-only,
16 volatile memory backup failed. A temperature bit alone clears when the drive cools. For any other
bit, check that the backup alerts are quiet, then plan a new drive.

For any other bit, treat the drive as dying: check the backups of every volume on it
(`docs/recovery/longhorn-disaster-recovery.md`), then replace it.

### `DriveMediaErrors`

The count never goes down, so the alert holds until the drive is replaced.

### `DriveSpareLow`

The drive is running out of blocks to remap onto. Replace it.

### `DriveWearHigh`

`percentage_used` is the vendor's estimate, and it can pass 100 on a working drive.

### `DriveReadingsFrozen`

The other alerts on this drive are reading old values. Read the pod log for the `smartctl`
error: `kubectl -n homelab logs -l app=smartctl-exporter --prefix`.

### `DriveReadingsMissing`

The exporter has no pod on the node, or `smartctl` has failed since the pod started. A target
that fails its scrape is `ScrapeTargetDown` instead.

### `NvmeTemperatureHot`

It reads `node_exporter`, not the exporter. A sensor that declares no maximum is not read.

## The edge and its probes

### `CertExpiringSoon`

Traefik serves a certificate that expires within 14 days, so its renewal has failed. One certificate
from Let's Encrypt covers every page. Traefik checks it at each start and about once a day.

- Run `uv run scripts/diagnostics/probe.py cert auth.local.<domain>` for the certificate Traefik serves.
  Use a `.local` name: a public name shows Cloudflare's own certificate, which looks healthy.
- Read Traefik's log for the ACME error. The usual cause is the Cloudflare token `cloudflare_dns_token`,
  which answers the renewal's check. [Rotate it](../../deploy/secret-rotation.md#daily-use). Landing a new
  token restarts Traefik, which then tries again.
- After any other repair, restart Traefik once with
  `sudo k3s kubectl -n homelab rollout restart deploy/traefik --field-manager=homelab-operator`. Every
  web page stops for a short time.

### `LanCannotReachEdge`

daniel-pi0 asks the shared ingress address (`k3s_metallb_ingress_vip`) once a minute. At least 10
of its last 15 checks got no answer, while Traefik's check inside the cluster passed. A device in
the house then waits or fails on every `.local.` page. Pi-hole's own shared address can fail the
same way. The alert stays quiet while daniel-pi0's own five-minute load is 2 or more, because a busy
Pi times out by itself.

- From another machine on the LAN, run `ip neigh show <address>` after a failed request. The
  hardware address it prints is the network card that answered.
- On daniel-box, compare it with `ip -br link`. While the cable is in, only the wired card may
  answer for the shared addresses. If the WiFi card does, take it down with
  `sudo ip link set <wifi card> down`. The `wifi-standby` check then fails, and nothing takes over
  from the cable, until you run the same command with `up`.
- If the wired card answered, read its link and errors with `ip -s link show <wired card>`, then
  the MetalLB speaker's log on daniel-box.
- If other machines on the LAN reach the address, the fault is daniel-pi0's own link.

### `PublicAddressUnreachable`

No request on a public Authelia route got a 200 for 30 minutes, while the probe of Authelia inside
the cluster passed. Uptime Robot's `Auth Health` monitor asks that route every 5 minutes, so a
working public path always has visitors. The alert stays quiet while the WAN check is down.

- Open the public login page from a phone that is off the home network.
- Check that the public DNS records point at the home address, and that Cloudflare reports no
  outage.
- Check the router's port forward to the ingress address.
- If the page opens, read the Uptime Robot dashboard. A paused or deleted `Auth Health` monitor,
  or a longer check interval, fires this alert.
  [Uptime Robot monitors](uptime-robot-monitors.md) records its settings.

### `IngressProbeFailedCritical`

The `blackbox_exporter` probe of a home-critical ingress route has failed for 2 minutes. A page
behind SSO, such as Zigbee2MQTT's, takes the warning `IngressProbeFailed` instead, because its
probe stops at Authelia.

- Read `probe_http_status_code` for the instance, then the workload's log.

### `ExtraProbeFailedCritical`

One of the hand-written `blackbox_exporter` probes of a critical target has failed for 2 minutes.

- Read `probe_http_status_code` or `probe_dns_lookup_time_seconds` for the instance, then the
  target's own log.
- If the Service behind the probe holds another LAN address than the probed one, delete the
  Service, because MetalLB does not move an allocation.

### `BlackboxExporterDown`

Every `blackbox-ingress` target has failed its scrape for 5 minutes, so the exporter is down or
unreachable and no ingress probe runs. The per-service ingress alerts go quiet while it lasts.

- Read the `blackbox-exporter` pod's events and log in the `homelab` namespace.

### `AutheliaSessionStoreDown`

The `authelia-redis` Deployment has had no available replica for 5 minutes. Sign-in sessions live
there, so the login page loads and no login is saved. Authelia's health check never reads the
store and stays green.

- Read the events and the log of the `authelia-redis` pod in the `homelab` namespace. A pod that
  cannot start usually misses its image, its volume or room on a node.

### `CrowdSecDown`

The `crowdsec` Deployment has had no available replica for 5 minutes. Traefik reads its ban list
and its request filter from that pod.

- Read the events and the log of the `crowdsec` pod in the `homelab` namespace.
- Traefik refuses every web page once an hour of reads has failed. From then on, use `kubectl` and
  not a web page for the repair. The pages return within about a minute of the pod.

### `CrowdSecNotReadByTraefik`

Traefik and `crowdsec` both run, but `crowdsec` has counted no ban list read from Traefik for
over 10 minutes. Either the reads do not arrive, or `crowdsec` refuses Traefik's key. Traefik refuses every
web page once an hour of reads has failed.

- Read the `handleStreamTicker` lines in the `traefik` pod's log. A 403 is a refused key, and a
  timeout is a network fault.
- Check the `crowdsec` target of Prometheus. If Prometheus cannot read it, the count is missing and
  Traefik may be fine.

### `CrowdSecAppSecVerifyFailed`

The `crowdsec-jobs` sidecar found no enabled appsec-config or appsec-rule, so the inline WAF is
not loaded. The bouncer fails open, so the edge is ban-list-only.

- Run `cscli appsec-configs list` in the `crowdsec` pod.
- Read the `crowdsec-appsec-verify` lines in the `crowdsec-jobs` container's log.

### `CrowdSecJobStale`

A `crowdsec-jobs` job has not finished a run within three of its periods, so the sidecar's
scheduler is hung or skips the job at every slot.

- Read the `crowdsec-jobs` container's log in the `crowdsec` pod. A pod restart clears a hung
  scheduler.

### `CrowdSecJobsExporterAbsent`

No `up{job="crowdsec-jobs"}` series has existed for 10 minutes, so the scrape job is gone from
`prometheus.yml`. The three CrowdSec sidecar verdicts are unmonitored, which is not the same as
healthy.

- Read the rendered `prometheus.yml` for the `crowdsec-jobs` job.

## Host checks

Each check writes a textfile under `/var/lib/node-exporter-textfile/` on its host.

### `CheckFailed` and `CheckNotReporting`

These two rules watch every check a host package lists. `CheckFailed` fires when a check's last
verdict is down, which means two readings a minute apart were both down. `CheckNotReporting` fires when no verdict newer than the check's deadline reached
Prometheus, so nothing watches what the check watches. The `check` label names the check, and the
description says what it does. A check with more to say has a heading below.

- The description names the check's unit. For `CheckFailed`, read `journalctl -u <unit>` on the
  host. For `CheckNotReporting`, read `systemctl status <unit>.timer` too, then
  `/var/lib/node-exporter-textfile/<check>.prom`.
- When the description names no unit, `checks:` in a `hosts/components/*/component.yml` names the
  check's timer.
- Some units write a verdict only after a clean run. A failed run of one raises
  `SystemdUnitsFailed`.
- `check="expected-checks"` means the host exports no list. Reinstall the host package if
  `/var/lib/node-exporter-textfile/homelab-expected-checks.prom` is missing on the host.
- A check whose timer the package stops shipping leaves the list with that install. If its `.prom`
  file stays, `HostCheckOverdue` fires once the file is past its deadline. Delete the file.

#### `apt-stamps`

Down means Ubuntu's own update job has not finished well for days, so the host may be missing
security fixes. The job hides its own failures, and this check reads the date stamps it leaves in
`/var/lib/apt/periodic`.

- Run `journalctl -t apt-stamps` on the host to read which stamp is old. `update-stamp` is the
  download of the package lists, and `upgrade-stamp` is the install.
- For `update-stamp`, run `sudo apt-get update` and read its errors.
- For `upgrade-stamp`, run `sudo unattended-upgrade --dry-run --debug`, and read
  `/var/log/unattended-upgrades/unattended-upgrades.log`.
- After the repair, run `sudo systemctl start apt-daily.service apt-daily-upgrade.service`. The
  next hourly check resolves the alert.

#### `b2-retention`

The daily job that locks the weekly backups in Backblaze has not had a good run for 26 hours. The
backups are still there and can be restored. The newest ones are not locked against deletion yet,
and each lock on the older ones lasts 7 days from the last good run.

- Read `journalctl -t b2-retention` on daniel-box. A `blocked:` line names a missing lock setting
  or a missing permission of the key.
- [What the daily sweep does](../../adr/background/longhorn-backup-tiering.md#what-the-daily-sweep-does)
  explains each message.

#### `checkout-sync`

Down means `homelab-checkout-sync` refused its last run, so that host's primary checkout is not
following master.

- `homelab_checkout_sync_refused` names the reason: a dirty tree (an untracked file counts), a
  branch other than master, a HEAD that origin/master does not descend from, an empty CI
  context set or walk bound, or a missing or refused GitHub token.
- Read `journalctl -t homelab-checkout-sync` on that host for the run's message.
- One untracked file parks the sync until it moves.
- A refused token means that GitHub no longer accepts `homelab_builder_github_token`. To store a
  replacement, run `secret.py set homelab_builder_github_token` (**operator-only**).
- A fetch that keeps failing writes no verdict.

#### `claude-config-render`

While it does not run, the triage and Renovate sessions keep reading the last published settings,
so a newly verified dotfiles tag or a changed overlay does not reach them.

- The unit's `ConditionPathExists=` skips a run while the dotfiles mirror has no
  `verified.json`, and a skipped run writes nothing. An alert for `claude-dotfiles-mirror`
  names that cause.

#### `claude-dotfiles-mirror`

Down means T2's config stays at the last verified tag.

- The mirror could not fetch the dotfiles repo.
- The newest tag is unsigned, is signed by a key other than the operator's, or does not descend
  from the last verified tag.
- Run `journalctl -t claude-dotfiles-mirror` on the host.

#### `claude-guardrail-audit`

Down means the auditd watches on Claude Code's guardrail paths are not all in place. Until it
clears, a write to a hook, a settings file or a memory store leaves no audit record. While the
check does not run, nothing reloads a watch that an auditd restart dropped.

- The check fails when auditd is not running, when kernel auditing is off, or when a guardrail
  path that exists has no watch.
- Run `journalctl -t claude-guardrail-audit` on the host, then `systemctl status auditd`.
- The check reloads the watches every 5 minutes, so a fixed host resolves the alert at the next
  run.

#### `claude-memory-sync`

- A run that the `ExecCondition` skips, because daniel-box's `MEMORY.md` is empty, writes
  nothing. An empty store is not a healthy state, so restore the store.

#### `claude-pipeline-timeline`

The journal inputs it saves rotate after about ten days, so a gap that long loses data.

#### `claude-update`

Down means the last weekly `claude update` on the host did not leave a newer or current version
that starts. Batches and the phone host keep the version from before the run. The timer runs every
Sunday, at 09:30 UTC on daniel-box and 11:30 UTC on daniel-server. A Sunday the host was off is not
caught up.

- Read `journalctl -t claude-update` on the host. It holds the command's output and the version
  the launcher starts.
- On daniel-server, `not updated` in that line means Prometheus held no good run of daniel-box
  from the last day. Clear daniel-box's run first, then start daniel-server's.
- To try again, run `sudo systemctl start homelab-claude-update.service`. A clean run clears the
  alert. Without one, the alert stays until the next Sunday.
- To go back to an earlier version, follow the component `CLAUDE.md`, *Going back to the Claude
  Code version before*.
- A timer you masked to stay on an old version shows as `CheckNotReporting`.

#### `worktree-sweep`

- A failed run names the removal, the stale checkout or the missing pruner in
  `journalctl -u homelab-worktree-sweep`.

#### `claude-worktree-sweep`

- A failed run names the removal, the stale checkout or the missing pruner in
  `journalctl -u homelab-claude-worktree-sweep`.

#### `disk-health`

Down means the root filesystem on daniel-box is above its threshold, or `df` failed. This check
is a warning. `LonghornDiskOverSchedulingFloor` is critical and fires at the same 75% on each
node's Longhorn disk.

- `homelab_disk_root_used_ratio{check="disk-health"}` holds the share it read, and the
  `disk-health` syslog tag holds the run's message.
- Longhorn stops scheduling replicas on the node at 75%, so free space before that floor.
  `sudo k3s crictl rmi --prune` frees containerd's unused images.

#### `docs-refresh`

The job that builds this site at 06:17 and 18:17 UTC failed, so the pages are old. The site itself keeps
serving.

- Read the alert's text first. When it names a pull request, an earlier run's pull request has not
  landed, and a new run cannot clear the alert until it has.
- Otherwise read the newest `failure-*.log` in `/var/lib/homelab/docs-refresh.d` on daniel-box.
- After the repair, run `sudo systemctl start homelab-docs-refresh.service`.

#### `etcd-restore-drill-vm`, `etcd-restore-drill-egress-fence`, `etcd-restore-drill-list-only` and `etcd-snapshot-offbox`

- [`k3s-etcd-restore.md`](../../recovery/k3s-etcd-restore.md) describes the two drills and says
  why the token stamp matters.
- Read the newest run directory under `/var/log/etcd-restore-drill` on daniel-server for the
  monthly drill. A run that dies before the fence leg writes no fence verdict.

#### `kubelet-shutdown-lock`

Down means the kubelet on the node holds no shutdown delay lock, so the next shutdown stops pods
without draining them and can abort Longhorn's ext4 journals.

- Read `{job="k3s"}` in `loki-homelab` for `Failed to start node shutdown manager`.
  `systemd-analyze cat-config systemd/logind.conf` prints the setting that the line names.
- Restart the node's k3s unit: `k3s` on daniel-box, `k3s-agent` on daniel-server and daniel-pi5.
  The lock check runs every 5 minutes, and its next run resolves the alert.

#### `longhorn-backup-health` and `recovery-kit`

- `LonghornBackupHealthFailed`, under *Storage* below, says what each word of the backup check means.
- [`longhorn-disaster-recovery.md`](../../recovery/longhorn-disaster-recovery.md) covers the backup
  plane.
- `recovery-kit` is down when the kit's last refresh is too old:
  [Refresh the kit](../../recovery/break-glass.md#refresh-the-kit).

#### `pi-power-wake`

Down means that a server is off after an outage and the Pi did not get it back, or that the Pi
could not wake a server after the next one.

- Run `/usr/lib/homelab/pi-power-wake status` on daniel-pi0. `journalctl -t pi-power-wake` there
  has the reason for each refusal.
- **`outage recorded` for a host that is off.** Press its power button. `2 of 2 wakes tried` with an
  old `last wake` means that the packets did not leave the Pi.
- **`address unknown` for a host.** The Pi learns the address from its neighbour table while the
  host answers a ping. Check that a `ping` from the Pi reaches the host.
- **`signal device: silent`.** The device that shows mains has not answered for a day. It is
  unplugged, off the Wi-Fi or on another address.
  `hosts/components/pi-power-wake/component.yml:defaults.pi_power_wake_signal_ip` names the address.

#### `pi-sd-health`

Down means one of three legs failed: the root filesystem's ext4 `errors_count` is nonzero or
unreadable, the rotated-log integrity verdict is bad or stale, or `/var/log` is not log2ram's tmpfs.

- The `pi-sd-health` line in `/var/log/pi-health/health.log` names the failing leg.
- Only a nonzero `errors_count` calls for an `fsck` and a card replacement.
- A `/var/log` that is not a tmpfs means log2ram is not mounted, for one of two reasons.
  Either log2ram refused to start at boot, or a `log2ram` package upgrade stopped it: the
  package's `prerm` stops the unit and its `postinst` waits for a reboot. A `log2ram` line in
  `/var/log/dpkg.log` since the last boot names the second. The package is held, so that
  upgrade ran by hand outside a planned window (#9940). Fix the cause if there is one, then
  reboot.

#### `pi-wireguard`

Down means that the backup VPN is not running, or that it runs on another key, port, address or
device list than its config. The cluster's VPN is not affected.

- Run `sudo /usr/lib/homelab/pi-wireguard-check` on daniel-pi0. `differ` in every field means
  that `wg0` does not exist.
- Read `journalctl -u homelab-wireguard -u homelab-secrets`. A failed decrypt leaves no config,
  and the service tries again every 30 seconds.
- `differ` in one field means that the running VPN is older than its config. Run
  `sudo systemctl restart homelab-wireguard`, which drops connected devices for a few seconds.

#### `renovate-running` and `renovate-lookups`

One hourly run writes both verdicts, so both stop together. The alert says nothing about Renovate
itself.

- A read of GitHub that fails logs `no verdict` with the error and writes nothing.
- Run `gh auth status` as the deploy user to check the login.

#### `sd-card-health`

The SD card of daniel-pi5 has returned errors. There is no hurry and nothing to save: that Pi
runs only second copies of services and holds no data.

- Buy a new card, then rebuild the Pi as the daniel-pi5 step of
  [Total loss, from the kit alone](../../recovery/break-glass.md#scenario-total-loss-from-the-kit-alone)
  describes. The other steps of that scenario do not apply.
- The count stays until an `fsck`, so the alert holds until the card is replaced.

#### `ucf-dist`

Down means a `*.ucf-dist` or `*.dpkg-dist` file under `/etc` has waited more than a day. `ucf`
writes the first and `dpkg` the second when an upgrade brings a new version of a config file that
carries a local edit: each keeps the installed file and leaves the package's version beside it. A
program whose packaged snippets need the new version fails until someone merges it, as AIDE 0.19
did with its `PidFile` group.

- Run `journalctl -t ucf-dist` on the host to read the pending paths, or
  `find /etc -name '*.ucf-dist' -o -name '*.dpkg-dist'`.
- For each one, run `diff <file> <copy>`. When the installed file carries no local
  edit, replace it with the dist copy. Otherwise merge the new defaults into the installed
  file by hand. Then delete the dist copy.
- A file the repo also manages, such as one the reconcile lines arm edits, keeps those edits
  only if the merge keeps them; the next reconcile reapplies its managed lines. Check that the
  new version still reads the setting the repo edits, and change the repo when it does not.
- The next hourly check resolves the alert. To check at once, run
  `sudo systemctl start homelab-ucf-dist.service`.

#### `ups-secondary-health`

Down means `upsmon.conf` is unreadable or has no `MONITOR` line, `nut-monitor` is not active, or
`upsc` cannot reach upsd. Until it is fixed, the host would not power off on FSD.

upsd runs on daniel-server, so daniel-box failing this check is expected while daniel-server is
down. daniel-box has no power-cut shutdown until daniel-server returns.

- Run `systemctl is-active nut-monitor` on the host. Then ask the UPS for its status. This prints
  the status and not the password in the file:

    ```bash
    upsc "$(sudo awk '$1 == "MONITOR" {print $2; exit}' /var/lib/homelab-secrets/etc/nut/upsmon.conf)" ups.status
    ```

- The `ups-secondary-health` syslog tag holds the run's message.

### `HostDiskFull`

A host filesystem has been over 90% full for 2 minutes.

- Read `df -h` on the host, then `du -xh --max-depth=1` on the mount.
- Longhorn stops scheduling replicas on a node at 75%, so a node root this full already
  refuses new replicas.

### `HostMemoryAvailableLow`

`MemAvailable` on daniel-server stayed under 8 GiB for 10 minutes. daniel-box has no such alert, by
the operator's ruling (`docs/claude/sessions/claude-code-rc-caps.md`).
The alert keeps firing for 3 hours after `MemAvailable` recovers, so one pressure incident
that dips above and below the floor is one episode. Inside one incident the gaps between dips
reach about 2.5 hours, and separate incidents are 7 hours or more apart. A resolved alert
therefore means the incident is over, not that memory came back for a moment.

- Read `free -h`, then the top memory cgroups. A fleet whose memory is mostly anon explains it,
  because `MemoryLow` cannot move anon pages out of RAM.
- Read `node_memory_Shmem_bytes` for the dip. Its baseline is about 1-3 GiB. A rise above that
  is files on a tmpfs, such as `/dev/shm`, which `MemAvailable` does not count. Read
  `df -h -t tmpfs` for the mount that holds them.

### `K3sConfigRestartFailed`

The last windowed restart of `k3s.service` on daniel-box did not end with the unit active,
under a new MainPID, with the node Ready past its restart. A run killed after it restarted k3s
ends here too.

- Read `journalctl -u homelab-k3s-restart -p notice` on daniel-box.
- Recover the node by hand if it is down.
- The unit makes one attempt per config hash. To allow another attempt, run `sudo rm
  /var/lib/homelab-k3s-restart/failed.sha256`. `docs/recovery/upgrades/k3s-upgrade.md` describes the unit.

### `K3sUnplannedRestart`

k3s.service on daniel-box started in the last hour, and no homelab-k3s-restart success, host
boot or k3s version change explains the start. The rule reads the start from the kubelet
scrape's `process_start_time_seconds`, because k3s serves the kubelet from its own process.
The alert stays firing for 20 minutes past that hour, and through a second restart.

- Every in-cluster API client read `503 apiserver not ready` for 20 to 40 seconds, so expect
  downstream log-error alerts from the same minute.
- Read `journalctl -u k3s -p warning` on daniel-box around the start for the exit's cause, then
  `systemctl show k3s -p NRestarts`.
- For an exit on a lost lease, read `free -h` and the top memory cgroups. Such an exit with
  `MemorySwapMax=0` in force reopens the systemd-oomd question that the operator closed on
  2026-12-03 ([#10000](https://github.com/DanielH2018/server/issues/10000)).
- A restart by hand also fires this alert. It resolves about 80 minutes after the start.

### `HostMetricsFileOld`

A warning. A timer rewrites the named textfile, and node_exporter serves the old one until it is
deleted. The limit is 10 minutes for `claude_cgroup.prom` and 5 days for
`homelab_k3s_restart.prom`, whose timer skips weekends and the first day of the month.

- `claude_cgroup.prom`: read `systemctl list-timers homelab-claude-cgroup-metrics.timer` and
  `journalctl -u homelab-claude-cgroup-metrics` on the host.
- `homelab_k3s_restart.prom`: read `systemctl list-timers homelab-k3s-restart.timer` and
  `journalctl -u homelab-k3s-restart -p notice` on daniel-box. While it is old,
  `K3sConfigRestartFailed` and `K3sConfigRestartPending` read an old verdict.

### `SystemdUnitsFailed`

A warning. The host's `systemd-units` check found a system unit in the failed state, and the
alert fires once per failed unit. For an Ubuntu timer job, or a unit that carries
`X-HomelabRerun=yes`, the check has already started it a second time, and that run failed too.

- Read `systemctl status <unit>` and `journalctl -u <unit> -b` on the host, and fix the cause.
- `systemctl reset-failed <unit>`, or a clean run of the unit, clears the state. The next
  check, within 5 minutes, resolves the alert.
- A summary that names no unit means the host wrote no `homelab_systemd_unit_failed` series.
  Either `systemctl` could not list the units (`journalctl -t systemd-units`), or the host's
  package predates the per-unit series. Run `systemctl --failed` on the host.
- Most failed jobs reach Discord through this alert alone. A job that names
  `OnFailure=homelab-alert@%n.service` has already posted from that hook, so Alertmanager sends
  its `SystemdUnitsFailed` to its `blackhole` receiver, which notifies nobody. Those jobs are the
  builder, the signer, the promotion after the reboot window, the Renovate agent, a Claude landing
  and a triage run. The alert stays visible in Karma, and after 48 hours it still escalates to
  `WarningUnresolved`, which pages.

### `TextfileCollectorError`

node_exporter's textfile collector on the host has failed for 10 minutes, so a file in
`/var/lib/node-exporter-textfile` is malformed or unreadable, and series are gone. An alert that
reads one of them stays quiet until the file is repaired.

- The summary lists the files seen in the last 7 days and missing now. A rejected file drops
  out of `node_textfile_mtime_seconds`, but so does a file a retired check stopped writing.
- A file that was malformed from its first write never reported an mtime, so the list can omit
  it. The node-exporter pod's log names the file it rejects.

### `AideCheckFailed`

The weekly AIDE scan ended with `status=down`. The rule carries `escalate: "false"`, so
Alertmanager repeats it daily and `WarningUnresolved` never pages it.

- The scan fails when a file changed that no package explains, when AIDE exited with an error
  and checked nothing, or when the previous week's run still held the lock.
- Review every unexplained path before you accept it. `sudo /usr/lib/homelab/aide-check
  --accept` records the new baseline.
- A reason ending in `original unavailable` means the run could not fetch the package copy of a
  conffile the lines arm edits. `sudo journalctl -t aide-check --since -7d | grep 'not kept:'`
  names why; `docs/hosts/security-tools.md` has the rest.
- `sudo systemctl start homelab-aide-check.service` re-runs the check. A pass clears this
  alert. A DOWN run exits 0, so the unit fails only when the run could not write its verdict.

### `RkhunterScanFailed`

The weekly rkhunter scan ended with `status=down`. The rule carries `escalate: "false"`, so
Alertmanager repeats it daily.

- The scan fails when rkhunter raised a warning, a suspect file or a possible rootkit, or when
  it wrote no summary.
- rkhunter reports an account change only on daniel-pi0 and daniel-pi5, which do not run AIDE. On a
  host that runs AIDE, the AIDE check judges account changes and rkhunter's account tests are off.
  An account change clears on the next run.
- `sudo systemctl start homelab-rkhunter-check.service` re-runs the scan. A DOWN run exits 0,
  so the unit fails only when the run could not write its verdict.

### `WiredLinkDown`

The node's wired link has had no carrier, or has been down, for 5 minutes, and the node runs
on its WiFi fallback. The node stays Ready and keeps serving Longhorn replicas over WiFi. A
Longhorn engine on the other node times out on those replicas after 16 seconds and returns
I/O errors, so ext4 aborts its journal and remounts the volume read-only.

- Restore the wire before anything else. Do not start with the Longhorn faults, the rebuild
  failures or the `critical medium error` lines: they are symptoms, and they stop once the
  link has carrier. `ip route get 1.1.1.1` on the node names the link it routes over.
- A cable in the wrong port reads the same as a pulled one. `ip -br link` on the node shows
  which port has carrier, and the rule reads only the link `k3s_node_static_link` names.
- After both nodes lose power, Longhorn salvages each volume to one replica, so the WiFi link
  is the only path to that replica until the rebuild ends. On 2026-11-20 five volumes
  remounted read-only on daniel-server while daniel-box ran on WiFi for 50 minutes.
- After a full power cycle the alert can fire about 20 minutes late, because Prometheus is
  recovering its own storage. Run `ip -br link` on both nodes at the first check.
- Once the link has carrier, `grep /dev/longhorn/ /proc/mounts | grep -E ' ro,|emergency_ro'` on
  each node lists any Longhorn mount that still refuses writes. A pod restart does not clear one:
  scale the workload to 0, wait for the volume to read `detached`, then scale it back.
- This rule reads carrier and the link's up state only. A link that keeps carrier while the gateway
  stops answering on it pages as `WiredGatewayUnreachable` instead.

### `WiredGatewayUnreachable`

The node has pinged the LAN gateway over its wired link for 3 minutes with no reply, while the
link keeps carrier. The wired default route (metric 100) still outranks the WiFi one (metric
600), so the node has no internet. Its traffic to the other node may fail too, and the WiFi
fallback never engages.

- Read the kernel journal for the link first: `journalctl -k -g eno1` on daniel-box,
  `journalctl -k -g enp88s0` on daniel-server. A run of `NETDEV WATCHDOG: ... transmit queue
  ... timed out` and `Reset adapter` lines from `igc` means the NIC's transmit queue hung. That
  was the cause on daniel-box on 2026-11-22, 2026-10-18 and 2026-10-28.
- Each node's package turns Ethernet flow control off on its wired link
  (`hosts/daniel-box/network/50-homelab-eno1.link`,
  `hosts/daniel-server/network/50-homelab-enp88s0.link`), because the switch sends the port PAUSE
  frames. The file goes live at a boot. `ethtool -a <link>` reads `RX: off` and `TX: off` once it
  has. If it reads `on` after a boot, the `Link File:` line of `networkctl status <link>` names the file that was applied.
- `journalctl -t wired-gateway` shows each failed run's ping output and the gateway's
  neighbour entry. `INCOMPLETE` means ARP got no answer over the link.
- If both nodes fire at once, the fault is on the wired path they share, not on one node's link.
  The router can still be up and answer over WiFi.
- The verdict reaches Prometheus only while Prometheus can scrape the node. If the outage cuts
  the scrape path, the node's `up` reads 0 instead, and `ScrapeTargetDown` pages after its own
  10 minutes. Alertmanager runs on daniel-box, so a page about daniel-box's own gateway arrives
  after the link recovers.


### `PiWatchdogFailed`

The last `pi-watchdog-health` line in `/var/log/pi-health/health.log` on daniel-pi0 names one of
two causes. Loki holds the same lines.

**`watchdog.service` has not been active for 30 minutes.** Only `wd_keepalive` can feed the
hardware watchdog then, and systemd can fail to start it: on 2026-12-03 a restart logged
`Failed to enqueue OnFailure=wd_keepalive.service job`.

- A stop, or a daemon that died, is the cause. A restart leaves the daemon running and raises
  nothing.
- Run `sudo systemctl start watchdog` on daniel-pi0.
- The first line that names the state dates the stop.

**The daemon rebooted the board in the last day.** The line ends with the daemon's own reason.

- `/var/lib/pi-health/watchdog.log` holds the errors the daemon logged before it, such as
  `file table overflow detected!` or a failed write to `/dev/watchdog`.
- The alert clears a day after the reboot. To clear it earlier, run
  `truncate -s 0 /var/lib/pi-health/watchdog.log` on daniel-pi0.

### `PiAuditFailed`

`pi-audit-health` on daniel-pi0 has read `status=down` for 30 minutes. Either `auditd.service`
is not active, or it is active and `/var/log/audit/audit.log` has had no write for an hour.

- `auditd` suspends logging when `/var/log` runs out of space, and only a restart resumes it.
  Read `df -m /var/log` first, then run `sudo systemctl restart auditd`.
- The `pi-audit-health` lines in `/var/log/pi-health/health.log` date the stop.

### `PiFilesystemReadOnly`

The SD card failed a write, and the Pi stopped writing to it. What already runs can keep running.
Do not reboot the Pi until a new card is ready, because it may not start again.

- For daniel-pi0, follow
  [daniel-pi0 must be rebuilt from a blank SD card](../../recovery/break-glass.md#scenario-daniel-pi0-must-be-rebuilt-from-a-blank-sd-card).
- For daniel-pi5, follow `sd-card-health` above.

### `PiPowerWakeHeld`

The do-not-wake file on daniel-pi0 is more than a day old, so the Pi wakes no server after an
outage.

- Once the planned work is over and both servers are up, run
  `/usr/lib/homelab/pi-power-wake release` on daniel-pi0.
- A release wakes a server that is still off when an outage took it down less than a day ago.

### The dotfiles user timers

The dotfiles repo installs `systemctl --user` timers. Each unit's `ExecStopPost` writes its run's
verdict to `/var/lib/node-exporter-textfile/<unit>@<user>.prom` as check `<unit>@<user>`. A failed
run, a timeout or a reported finding writes 0. The rules below, up to `OtelSavingsRollupFailed`,
fire on that 0, and the alert's `check` label names the user whose timer failed.

- The unit runs as that user. To read its journal from any login in the `systemd-journal`
  group, filter on the user's uid:
  `journalctl _UID=$(id -u <user>) --since -2d | grep <unit>`. `journalctl --user` reads
  only the caller's own journal, so from the operator's login it shows nothing for
  `@claude`.
- The verdict holds until the unit's next run, so a fixed cause keeps the alert firing
  until then. To refresh the verdict once the cause is fixed, start the unit as that user:
  `sudo systemctl --user -M <user>@ start <unit>.service`.
- No `NotReporting` rule watches these checks. `HostCheckOverdue` pages a verdict older
  than the deadline the unit writes beside it.
- A timer disabled on purpose clears its own file through `unit-verdict --clear <unit>`,
  so a leftover file means the clear did not run.

### `ClaudeTranscriptScanFailed`

The transcript scan wrote verdict 0 with an exit status other than 3. It is critical,
because exit 1 means a credential reached a Claude transcript or Loki. A run that died
without an exit status, such as a timeout's signal, pages here too.

- Read the run's journal as the section above says, for the user in the `check` label.
  Exit 1 names the finding.
- A user's first scan that runs can exit 1 on findings that no baseline has accepted yet. Read
  each finding by rule and file before you rotate or baseline anything.
- Rotate an exposed credential before anything else. `docs/deploy/secret-rotation.md`
  has the procedure.

### `ClaudeTranscriptScanCouldNotRun`

The transcript scan exited 3: it could not run, so nothing was scanned for credentials.
`unit-verdict` writes the exit status as `homelab_check_exit_status` beside the verdict,
and this warning fires on verdict 0 with exit status 3.

- Read the run's journal as the section above says. A common cause is no gitleaks or no
  otelq on that user's `PATH`.
- After fixing the cause, start the unit as that user to refresh the verdict. The timer
  runs once a day, so otherwise the warning stays up for up to a day.

### `RetentionSweepFailed`

The retention sweep failed, so the files it prunes stay on disk until a run succeeds.

- Run `journalctl --user -u retention-sweep.service -p err` as the user in the `check`
  label.

### `OtelSweepWatchFailed`

The daily telemetry check exited non-zero on daniel-box. Exit 1 means it has a finding, listed
under `FINDINGS:` in the journal. Any other exit means the run itself failed.

- Run `journalctl --user -u otel-sweep-watch.service` as the user in the `check` label. Each
  finding names its cause.
- A session `exporting nowhere`: that machine is silent. The `otel-review` skill checks its export
  pipeline.
- A count of Claude errors, such as `OAuth refresh token is no longer valid`: telemetry works.
  Fix the error, which for an expired login means signing in again as the user whose sessions
  report it.
- `unreachable` for a host or for Loki: restore the connection, then read the next run.

### `OtelSavingsRollupFailed`

The day's telemetry savings rollup was not appended on daniel-box. The next successful run
fills every missed day that Loki still holds, so the alert needs no hand repair of the data.

- Run `journalctl --user -u otel-savings-rollup.service` as the user in the `check` label.
- To clear the alert before the next night's run, fix the cause, then run
  `systemctl --user start otel-savings-rollup.service` as that user.

### `ClaudeDotfilesTagOld`

The newest dotfiles tag the operator signed is over 30 days old. The alert triage and Renovate
sessions take their deny rules and auto mode settings from that tag, so later changes to them have
not reached those sessions. It stays a warning and never pages as a critical.

Only the operator signs. A new tag carries every settings change since the last one, removed deny
rules included, so read `git diff <last tag> origin/main -- home/.chezmoitemplates` first. On
daniel-box, take the next free number after the listed tags:

```bash
cd ~/.local/share/chezmoi
git fetch origin --tags
git tag -l 't2-*'
git tag -s -m "T2 config" t2-<n> origin/main
git push origin t2-<n>
```

The mirror runs every 15 minutes. `journalctl -t claude-dotfiles-mirror -n 1` then reads
`verified tag t2-<n>`, and the alert clears.

### `ClaudeTriagePollNotReporting`

No `claude-triage-poll` verdict newer than 660 seconds reached Prometheus for 7 minutes, so the
monitor triage poll has not completed a clean run.

- The timer most likely stopped firing. A run that fails raises `SystemdUnitsFailed`, which
  holds this alert through an Alertmanager inhibit. This alert alone therefore means no run
  left the unit failed.
- Read `systemctl status homelab-claude-triage-poll.timer` and `journalctl -u
  homelab-claude-triage-poll` on daniel-box.
- If `claude_code_triage_enabled` is false on purpose, delete this rule.

### `ClaudeTriageNotDiagnosing`

The newest three or more triage runs in a row ended without a diagnosis, so an alert opens a run
that tells you nothing.

- Read the newest reports under `https://artifacts.daniel-hunter.com/a/daniel-box-claude-triage/`.
  Each gives the run's state and, when a session ran, why it stopped.
- `failed` means the session returned an error or nothing. A spent Claude limit and a lapsed
  login both end this way, and the report quotes the session's own words.
- `timeout` means the session ran past its wall clock. `inconclusive` means it reached its budget
  or turn cap, or named a cause with low confidence.
- `capped` means the daily cap was reached, so no session ran. Look for an alert that keeps
  falling, and route it to `none` in
  `hosts/components/claude-code/templates/claude-triage-pins.j2` if triage cannot help with it.
- To clear the alert, start a drill (*Alert-triggered triage* in
  `docs/claude/sessions/claude-agent-user.md`). One run that ends `diagnosed` resets the count.

### `FanoutBatchNeedsInput`

A fan-out batch of this repo ended `needs-input` with an open PR and has stood that way for 3
hours. The session that started the batch is told when it stops and usually finishes it, so that
session may be gone. A batch that needs input and has no such PR pages through `fanout-alert@`
when it stops, not here (`scripts/dev/fanout_lib/notify.py:gauge_counts`).

- To find the PR, read `~/.local/state/fanout-server-lander/operator-waits.json` on daniel-box as
  `ubuntu`. An entry with `"reason": "needs-input"` and no `until` is a batch that still waits.
- To see why the batch stopped, read its line in `fanout.py place status <run-id>`. `fanout.py
  place runs` lists the run ids.
- Finish the batch: land the PR, resume it with `fanout.py place resume`, or close the PR and run
  `fanout.py place abandon`. The alert clears at the timer's next pass after the PR merges or
  closes, within 10 minutes.
- A batch that waits for an operator ruling paged when it stopped, and this alert fires for it
  too when the ruling takes longer than 3 hours.
- The lander reads the records of the last 48 hours, so the alert clears after 48 hours even
  when the PR is still open.

### `RenovateAgentLandsNothing`

The newest 14 or more Renovate agent sessions in a row landed no PR, so the agent spends a session a
day and achieves nothing.

- Read the `nominated, not landed` line of the latest digests in Discord. It gives each PR's reason.
- The same reason every day is the fault: a check that refuses every PR, an expired token, or a
  `DEPLOY_HOLD` nobody cleared.
- No nominations at all means the session finds nothing it may land. Compare
  `gh pr list --author app/renovate` with *Scope* in `hosts/components/renovate-agent/CLAUDE.md`.
- The next PR the agent lands clears the alert. To stop the agent instead, set
  `renovate_agent_enabled: false` in `hosts/daniel-box/vars.yml`.

## Power

The UPS is USB-attached to daniel-server, and the `nut` role's pod there runs upsd, the
driver and the primary `upsmon`. Each node runs a secondary `upsmon` that powers it off when
the primary raises FSD. `k8s/roles/nut/CLAUDE.md` has the shutdown chain.

### `UPSOnBattery`

NUT reports `ups.status` OB for 1 minute: mains power is gone and the UPS carries the load.

- Check the mains supply. The summary carries the charge and the runtime left.
- Two triggers raise FSD, and both nodes shut down at the first: `nut_onbatt_shutdown_delay`
  (`k8s/roles/nut/defaults/main.yml`) of 480 seconds on battery, and a low battery while on
  battery. The NUT driver reports a low battery under 270 seconds of runtime, or under the UPS's
  `battery.charge.low` (`k8s/roles/nut/templates/config/ups.conf.j2`).
  Prometheus and Alertmanager go down with the nodes, so no later page arrives.

### `UPSBatteryLow`

The battery charge is under 50% with mains power on, for 10 minutes.

- Read the charge history in Prometheus. A charge that does not recover over a few hours
  means the battery is failing.

### `UPSRuntimeLow`

The UPS has estimated under 720 seconds of runtime for 10 minutes, with mains power on. A clean
stop of both nodes can take 711: 480 on battery (`nut_onbatt_shutdown_delay`), then up to 231 for
both nodes to power off. A power cut could therefore empty the battery first.

- After a recent power cut, the battery is recharging. Read the estimate again once the charge is
  back at 100%.
- Read `network_ups_tools_ups_load`. The estimate falls as the load rises, so stop what is busy.
- With a full charge and a normal load, the battery has aged. Plan a replacement.

### `UPSReplaceBattery`

NUT reports `ups.status` RB for 10 minutes: the UPS's own self-test says the battery needs
replacing. This trips before charge or runtime read low.

- Replace the battery.

### `UPSSensorAbsent`

The NUT exporter answers its scrape but publishes no series for one arm for 10 minutes, so
the UPS is unmonitored on that arm. A renamed or removed series is the usual cause.

- Read nut-exporter's `/ups_metrics` for the series it does publish.

## Storage

`docs/recovery/longhorn-disaster-recovery.md` holds the Longhorn restore procedures, and
`docs/recovery/drills/volume-snapshot-drills.md` the snapshot revert.

### `HostFilesystemReadOnly`

`/` or `/boot` on daniel-box or daniel-server is mounted read-only. The kernel does that after an
error on the system disk. Logs on that disk stop, so the log alerts about the host go quiet.

- Read `sudo dmesg --level=err,warn` on the host for the disk or file system error.
- Check the drive against the alerts under *Drive health*, then reboot so that the boot checks
  the file system.
- If daniel-box's own system disk locks, Prometheus can stop with it. Then only the outside
  watchdog reports.

### `HostFilesystemRemountedReadOnly`

The kernel remounted a filesystem read-only in the last hour. An `sdX` device is a Longhorn
iSCSI volume, and its workload cannot write until the volume detaches and reattaches.

- Read `{job="syslog", program="kernel"}` in `loki-homelab` for the device and the errors before
  it.
- Scale the workload to 0, wait for the volume to read `detached`, and scale back. A rollout
  restart does not detach the volume, so it does not clear the mount.

### `KubernetesPodSessionOpened`

The API server accepted an exec, attach, port-forward or debug-container request. Automation here
opens none, so the usual cause is a hand-run `kubectl exec`.

- Read `{job="k8s-audit"} |~ "\"subresource\":\"(exec|attach|portforward|ephemeralcontainers)\""`
  in `loki-homelab`. `user.username` names who asked, `objectRef` names the pod, and
  `requestURI` holds the command.
- Each session logs two lines, one when it opens and one when it closes, so the count in the
  alert is about twice the number of sessions. The alert clears 15 minutes after the last line, and
  a longer session fires it again when it closes. It is critical, so a hand-run session also sends
  an email and mentions in Discord.

### `KubernetesRbacChangedOutsideFlux`

A Role, a ClusterRole or a binding was written by something other than Flux, the API server or
k3s's start-up apply. The usual cause is an operator's `kubectl delete` of an object Flux does not
prune. k3s writes three objects of its cloud controller at start, and the rule leaves out those three
by name. A k3s upgrade that adds another object of its own raises this alert once.

- Read `{job="k8s-audit"} |= "\"apiGroup\":\"rbac.authorization.k8s.io\"" != "\"user\":{\"username\":\"system:serviceaccount:flux-system:kustomize-controller\""`
  in `loki-homelab` for the user, the verb and the object. An `impersonatedUser` field names the
  identity a request borrowed.
- Flux puts back an object it owns at its next reconcile. Delete one it does not own by hand.

### `KubernetesCredentialTaken`

An account outside the rule's list read a Secret, or an account other than a node or the controller
manager made a ServiceAccount token or approved a certificate. The usual cause is a hand-run
`kubectl get secret` with the admin kubeconfig.

- Read `{job="k8s-audit"} |~ "\"resource\":\"(secrets|serviceaccounts|certificatesigningrequests)\""`
  in `loki-homelab`. `user.username` names who asked, and `objectRef` names what.
- An app that a change lets read Secrets belongs in the rule's list. `test_security_log_rules.py`
  fails until a role's reader is there. A chart that k3s installs runs under a `helm-…` account of
  its own and raises this alert once.
- For a read that nobody can explain, rotate that Secret's value and the account's token.

### `HostLoginWithUnknownKey`

sshd accepted a login whose key is not in the rule's list, or one without a key. The usual cause is
a new device.

- Read `{job="authlog"} |= "Accepted "` in `loki-homelab` for the user, the address and the
  fingerprint.
- To add a device, put its fingerprint in the rule before its first login. `ssh-keygen -lf <file>`
  prints it. Keep the device's name out of the repository.
- For a login that nobody can explain, remove the key's line from that user's `authorized_keys`,
  then read what the session did.

### `HostAccessRulesChanged`

A program other than `dpkg` wrote a sudoers file or an sshd configuration file, or changed its owner
or mode. The usual cause is an edit by hand.

- Read `{job="audit"} |~ "key=\"(actions|sshd)\""` in `loki-homelab`. `exe` names the program,
  and `AUID` names the user who logged in.
- The rule does not count the account files, which `usermod` writes in ordinary use. The weekly AIDE
  run judges those.

### `NotesAccessAnswered`

Someone answered Authelia's consent page. Only the notes connector's sign-in shows it, so an app has
just asked for the vault. A refusal counts too.

- Expect it when you connect or reconnect the notes connector.
- When nobody did, change your password, then rotate `authelia_oidc_hmac_secret`, which ends every
  token Authelia has issued.

### `KubeletCSIMountReadOnly`

A CSI mount went read-only after an iSCSI stall, behind a Longhorn volume that still reads
healthy.

- Scale the workload to 0, wait for the volume to read `detached`, and scale back. A rollout
  restart does not clear it.

### `LonghornReplicasDisagree`

Longhorn hashes every snapshot on both copies of a volume, on the schedule in
`k3s_longhorn_snapshot_data_integrity_cronjob`. This fires when the hashes of one snapshot
differ. One message lists every volume the check found.

Do not delete or revert a snapshot, replica or volume. Report each volume to the operator.

- Read which line each volume logged:
  `uv run python scripts/diagnostics/probe.py loki-query '{namespace="longhorn-system"} |~ "FailedSnapshotDataIntegrityCheck|Detected corrupted replica"' --since 24h --limit 200 --timeout 30`
- `FailedSnapshotDataIntegrityCheck` means that Longhorn could not tell which copy is right. It
  marks neither copy bad and repairs nothing.
- `Detected corrupted replica` means that Longhorn decided which copy is wrong. It marks that
  copy bad and rebuilds it from the other one.
- To find the app, run `kubectl get pv <volume>`. The CLAIM column names it.
- The alert clears 6 hours after the last line. That says nothing about the copies: a volume
  Longhorn did not repair can still disagree.

### `LonghornVolumeDetachedWhileUnmounting`

A pod on the other node waited for a volume, so Longhorn deleted the old pod's volume
attachment. The old node may still have been unmounting the volume, and then the last writes
are lost ([#13273](https://github.com/DanielH2018/server/issues/13273)). The alert names the
old pod.

Do not delete or revert a snapshot, replica or volume. Report the volume to the operator.

- Read the volume's name from the line Longhorn logs just before the delete:
  `uv run python scripts/diagnostics/probe.py loki-query '{namespace="longhorn-system"} |= "cleaning up volume attachment"' --since 24h --timeout 30`
- Check the app's data, above all what it wrote just before the old pod stopped.
- The alert clears 6 hours after the line. That does not mean the data is intact.

### `LonghornVolumeDegraded`

Longhorn keeps two copies of each volume, one on daniel-box and one on daniel-server. The alert
names the volume and its state.

**`degraded` means that one copy is left.** The app keeps working. This usually clears by itself:
Longhorn waits 10 minutes for the lost copy to come back
(`replica-replenishment-wait-interval`), then builds a new one.

1. Check that both nodes read `Ready` with `kubectl get nodes`. A copy cannot be rebuilt while its
   node is off, so bring the node back first.
1. List the volumes that are not whole:

    ```bash
    kubectl -n longhorn-system get volumes.longhorn.io -o json | jq -r '.items[] | select(.status.robustness | IN("healthy", "unknown") | not) | [.metadata.name, .status.kubernetesStatus.pvcName, .status.robustness] | @tsv'
    ```

1. If both nodes are `Ready` and the volume is still on the list after an hour, check that
   `LonghornDiskOverSchedulingFloor` does not fire. Longhorn builds no copy on a disk that is over
   75% full.

**`faulted` means that Longhorn has no good copy, and the app cannot read its data.** Follow
[Does daniel-server hold a usable copy?](../../recovery/longhorn-disaster-recovery.md#does-daniel-server-hold-a-usable-copy)
before you restore anything.

In both states, do not delete the volume, a replica or a snapshot, and do not reboot the node that
holds the good copy.

### `LonghornBackupHealthFailed`

The check that reads the backups every 10 minutes found a fault. The apps and their data are not
affected. The alert names the fault in one word, and a second fault opens a second alert.

To read the full message, run `journalctl -t longhorn-backup-health -n 5` on daniel-box.

| Word in the alert | What it means | What to do |
|---|---|---|
| `errored-backups`, `failed-jobs` | A backup failed in the last 24 hours. | Wait. It clears when a later backup of the same volume succeeds, or 24 hours after the failure. |
| `freshness`, `tier-coverage` | A volume, or every volume, has no recent backup. | For a daily volume, wait for the next night's run. The `longhorn-seed` job repeats a missed weekly backup. If the alert is still there a day later, read the message. |
| `targets` | A backup store does not answer, or none is set. | If `B2Unreachable` fires too, start there. Otherwise read the message for the store's own error. |
| `restore-drill` | The test that restores a backup is overdue, or it leaves a volume out. | The backups exist, but nothing has proved them lately. The message names the volume. |
| `etcd-s3` | The newest copy of the cluster's database outside the house is too old. | Run `kubectl get etcdsnapshotfiles.k3s.cattle.io` for the copies that exist. A row with an `s3://` location is outside the house. |
| `trim` | The job that hands back free space failed or did not run. | No backup is at risk. Read the pod log that the message names. |
| `recurring-jobs`, `backup-list`, `recurring-job-logs` | The check could not read the cluster. | Wait for the next run. If it stays, the Kubernetes API or its read-only account is the fault. |
| `failed-restore` | A backup failed its restore test twice. | `LonghornRestoreTestFailed` reports this one, with its own steps. |

An alert without a word means that the check itself failed. The same journal has its error.

Do not delete a backup or a snapshot to clear this alert. To back up a volume at once, use
*Create Backup* on the volume in the Longhorn UI. [After a whole-cluster cold
start](../../recovery/longhorn-disaster-recovery.md#after-a-whole-cluster-cold-start-both-nodes-down-at-once)
describes the job that repeats a missed weekly backup.

### `LonghornVolumesMissing`

Either no `up{job="longhorn"}` series exists, so the scrape job is gone from `prometheus.yml`,
or the scrape works and `longhorn_volume_robustness` is missing. Replica redundancy is
unmonitored while this fires, which is not the same as healthy.

- Read `uv run scripts/diagnostics/probe.py targets` for the `longhorn` job, then the
  longhorn-manager pods' logs.

### `LonghornDiskOverSchedulingFloor`

A Longhorn disk is past 75% used. Above that floor Longhorn places no replica on the node, so
with two replicas a rebuild or a new volume stays degraded.

- The disk shares the node's root filesystem, so containerd's unused images count too. Run
  `sudo k3s crictl rmi --prune` on the node.
- Then read `df -h /` and Longhorn's per-volume `actualSize` for what else holds the space.

### `LonghornSnapshotNearCap`

A claim's snapshot space is at 90% of its cap. Longhorn refuses new snapshots at the cap rather
than pruning, so the next deploy of the service fails until snapshots are deleted by hand.

- Delete snapshots of the volume by hand, keeping the ones a revert needs
  (`docs/recovery/drills/volume-snapshot-drills.md`).

### `LonghornSnapshotCapUnmonitored`

A claim declares a snapshot cap and has no `longhorn_snapshot_actual_size_bytes` series, so
its snapshot headroom is unmonitored, which is not the same as empty.

- Check that the volume exists and that the `longhorn` scrape job still exports the series.

### `PVCFull`

A claim is over 85% full. A claim cannot borrow space.

- For `zot-data`, first read the newest `zot-tagger` Job's log for `the sweep is skipped`. When
  every run prints it, a Kustomization is suspended or not ready, so no old `keep-` tag is
  deleted and the count does not bound the store. Find it with `kubectl get kustomizations -A`
  and resume or repair it.
- If the sweep runs, lower `zot_k8s_keep_versions` in `k8s/roles/zot/defaults/main.yml`, then let
  `promote` apply it. zot fills the claim with old image versions, and its garbage
  collection, which runs every `zot_k8s_gc_interval` (12h), removes the ones past the count. The
  images the cluster runs do not count.
- For any other claim, expand the volume in its role's PVC template, then let `promote` apply it.

### `PVCInodesFull`

A claim has used over 85% of its file slots (`inodes`), the number of files its filesystem can hold. At 100% no
file can be created, although bytes are free.

- Expand the volume in its role's PVC template, then let `promote` apply it. The filesystem gains
  file slots in proportion to its size.
- `kubelet_volume_stats_inodes_used` and `kubelet_volume_stats_inodes` hold the claim's counts.

### `PVCCoverageShortfall`

Fewer claims report `kubelet_volume_stats` than the rule's floor. PVC fullness is unknown, not
fine.

- Read the `kubernetes-kubelet` targets, one per node, with `uv run
  scripts/diagnostics/probe.py targets`.

### `EtcdDBNearQuota`

The etcd database is near its 2 GiB quota. At the quota etcd rejects every write and the
control plane stops.

1. On daniel-box, run `sudo systemctl restart k3s`. The control plane stops briefly. At start,
   etcd shrinks its database file when at least 100 MB can be freed, and k3s clears the no-space
   alarm. Clearing that alarm is read from the k3s source and is untested.
1. Read the size again with
   `uv run python scripts/diagnostics/probe.py metric 'max(apiserver_storage_size_bytes)'`.
1. If the size stays high, the space is live data. Find what writes so much, or raise
   `--etcd-arg=quota-backend-bytes` in `hosts/components/k3s-server/component.yml`. Change the
   number in the alert rule with it, because
   `hosts/tests/k3s/test_etcd_quota_and_its_monitor_agree.py` holds the two equal.

- `docs/recovery/k3s-etcd-restore.md` holds the restore procedure if the control plane is already down.

## Nodes

### `K3sServerDown`

More than 5 scrapes of the kubelet on daniel-box failed in 10 minutes. k3s there is stopped, hung
or restarting in a loop. Running apps mostly stay up, but nothing restarts, schedules or deploys.
Alerts about backups, Flux and volume claims that arrive with this one are its effects.

- On daniel-box, read `systemctl status k3s` and `tail -n 200 /var/log/k3s.log`.
- A crash loop reads `active` between two restarts, so the unit state alone proves nothing.
- A planned restart or upgrade that keeps k3s away for 6 minutes also fires this.
- For a restart that never returns, read the
  [break-glass scenario](../../recovery/break-glass.md#scenario-systemctl-restart-k3s-never-returns-after-an-api-server-flag-change).

### `K8sNodeNotReady`

Kubernetes has not read daniel-server as Ready for 2 minutes. The node is off, hung or cut off
from daniel-box. Services pinned to it stay down. Other apps without saved data move by
themselves in about 6 minutes, and those with saved data wait for a hand step. The Node column of
the [services page](../../reference/services.md) says which are pinned there and which can move.

- Check daniel-server's power and console first.
- On daniel-box, `kubectl describe node daniel-server` gives the time and reason of the last
  change under *Conditions*. `Unknown` means the kubelet stopped reporting. `False` means it
  reports a fault of its own.
- `kubectl get pods -A -o wide --field-selector spec.nodeName=daniel-server` lists what was
  running there.
- If the node cannot come back soon, follow *Scenario: daniel-server is dead, daniel-box
  survives* in `docs/recovery/break-glass.md`. A pod with a Longhorn volume does not move on its
  own.
- Expect other alerts beside this one. Nothing holds them back, because an inhibit could hide a
  second fault.

The weekly reboot takes the node down on purpose. Alertmanager's `weekly-reboot` mute holds this
page through that window, as it does for every paging alert.

The rule cannot report every loss:

- It cannot report daniel-box. Prometheus, Alertmanager and kube-state-metrics are pinned there, so
  that they outlive daniel-server. The `alertmanager-watchdog` check on Healthchecks.io pages
  instead, and it names no server.
- It works poorly after a sudden power loss to the house. Both nodes go off together, and
  Prometheus needs minutes to recover its storage once power is back.

### `K8sOtherNodeNotReady`

Kubernetes has not read a node other than daniel-box and daniel-server as Ready for 5 minutes. The
alert names the node. Only the pods pinned to it are affected: such a node holds no Longhorn
replica, and its state holds back no k3s upgrade and no restart (`hosts/lib/k3s_gates.py:NODES`).

- Check the node's power, network cable and console first.
- On daniel-box, `kubectl describe node <node>` gives the time and reason of the last change under
  *Conditions*. `Unknown` means the kubelet stopped reporting.
- A k3s agent that restarts while daniel-box is down starts no pod until daniel-box answers, so
  bring daniel-box back first.

### `K8sNodesUnbalanced`

For an hour, both nodes have been Ready while pods reserved a much larger share of daniel-box's
memory than of daniel-server's. Kubernetes places a pod once and never moves a running one, so
the pods that left daniel-server in an outage or a drain stay on daniel-box. daniel-box then
runs short of memory, and it holds the control plane.

The remedy is to restart the pods that prefer daniel-server, largest first. The preference is the
`affinity` that `scripts/renderer/builders/workload.py:node_affinity_preference` writes, and the
scheduler follows it when it places the replacement. No pod tied to a node carries it, and none
of the edge, DNS or storage pods do.

1. Read both shares:

    ```bash
    uv run python scripts/diagnostics/probe.py metric 'homelab:node_memory_requests:ratio'
    ```

1. List the Deployments to restart, with the memory that each one reserves:

    ```bash
    kubectl get pods -A --field-selector spec.nodeName=daniel-box,status.phase=Running -o json | jq -r '
      def mib: if endswith("Gi") then rtrimstr("Gi") | tonumber * 1024
               elif endswith("Mi") then rtrimstr("Mi") | tonumber else 0 end;
      [.items[]
        | select([.spec.affinity.nodeAffinity.preferredDuringSchedulingIgnoredDuringExecution[]?
            .preference.matchExpressions[]?.values[]?] | index("daniel-server"))
        | select(.metadata.ownerReferences[0].kind == "ReplicaSet")
        | {ns: .metadata.namespace,
           deploy: (.metadata.ownerReferences[0].name | sub("-[^-]+$"; "")),
           mib: ([.spec.containers[].resources.requests.memory // "0" | mib] | add)}]
      | sort_by(-.mib)[] | "\(.mib) MiB\t\(.ns)\t\(.deploy)"'
    ```

    If the list is empty, the imbalance has another cause. `kubectl describe node daniel-box`
    shows which pods reserve the most.

1. Check that no promotion runs, because a restart can fail its health check. This command prints
   nothing when none is queued or in progress:

    ```bash
    gh run list -R DanielH2018/server --workflow promote.yml -L 20 --json status,url \
      -q '.[] | select(.status != "completed")'
    ```

1. Restart the first Deployment on the list, and wait for it (**operator-only**):

    ```bash
    sudo k3s kubectl -n <namespace> rollout restart deploy/<name> --field-manager=homelab-operator
    sudo k3s kubectl -n <namespace> rollout status deploy/<name> --timeout=10m
    ```

    An app with a volume is down until Longhorn attaches the volume on daniel-server. Keep the
    field manager. Flux removes the restart annotation that kubectl's default manager writes,
    and that restarts the pod a second time.

1. Repeat the last two steps down the list, until the gap between the two shares is under 0.35 or
   the list is empty.

The weekly reboot takes both nodes down together and leaves the pods spread evenly. An alert that
follows it has another cause.

## Pods

### An app does not start or keeps restarting

This section covers `K8sDeploymentZeroAvailable`, `K8sDeploymentReplicasUnavailable`,
`K8sDeploymentRolloutStalled`, `K8sContainerCrashLooping` and `K8sDaemonSetUnavailable`.

**Wait first.** Of the 31 such alerts in the four weeks to 2026-12-30, 29 cleared by themselves
within 45 minutes. Most follow a deploy, a reboot or a slow image download.

If it lasts longer, read these in order. They change nothing:

```bash
kubectl get pods -A -o wide | grep <app>
kubectl -n <namespace> describe pod <pod>
kubectl -n <namespace> logs <pod> --all-containers --previous --tail=50
```

| Reason in `describe` | What it means |
|---|---|
| `ImagePullBackOff` | The image cannot be downloaded. Check zot and the internet connection. |
| `CrashLoopBackOff` | The app starts and stops again. The last command shows its final lines. |
| `OOMKilled` | The app used more memory than its limit. |
| `CreateContainerConfigError` | A secret or a config the pod needs is missing. |
| `FailedAttachVolume`, `Multi-Attach error` | Its volume is still attached to the other node. This can take several minutes. |
| `FailedScheduling` | No node has room. See `K8sPodUnschedulable` below. |

To restart an app, use the restart command in *K8sNodesUnbalanced* above, with its field manager.
If the alert began just after a deploy, `promote` holds or puts back a version that does not come
up, so read `uv run python scripts/diagnostics/probe.py landing` before you restart anything.

### `AutofixBridgeDown`

`up{job="autofix-bridge"}` has been 0 or missing for 10 minutes.

- Read the `autofix-bridge` pod's events and log in the `homelab` namespace.
- A missing series with a running pod means the scrape job is gone from `prometheus.yml`.

### `AutofixBridgeStale`

The scrape works, but the loop is hung or never completes a cycle. Either the cycle's
`homelab_check_last_run_timestamp_seconds` has aged past its deadline, or the exporter serves
no `homelab_check_success`.

- Read the `autofix-bridge` pod's log in the `homelab` namespace. A pod restart clears a hung
  loop. `docs/monitoring/alerting/autofix-bridge-actuators.md` describes the planes it runs.

### `K8sJobCreationRateHigh`

The apiserver has accepted more than 100 new Jobs an hour for 2 hours. The normal peak is 31 an
hour. A controller that recreates its Job in a loop does this, and each Job can read as
completed, so no Job alert fires. The loop costs CPU and disk writes and grows etcd.

- Run `kubectl get jobs -A --sort-by=.metadata.creationTimestamp` and find the name that keeps
  coming back.
- Read `kubectl get events -A --sort-by=.lastTimestamp`, then the log of the controller that
  owns the Job.

### `K8sPodUnschedulable`

A namespace has held an unschedulable pod for 15 minutes. Read the pods' `FailedScheduling`
events first. Most causes are real: a full node, a taint, or a node selector no node meets.

The case this section covers is a phantom CPU reservation. The scheduler refuses a small pod
on `Insufficient cpu`, while `kubectl describe node` shows requests well under allocatable.
It happened on daniel-box after a reboot on 2026-12-06. A k3s restart cleared it, but the
kubelet's start-up admission then refused about 25 running pods with `OutOfcpu`. No recovery
short of a k3s restart is known. Capture the state below while it is live, before anyone
restarts k3s.

1. Read the scheduler cache against the API. The scheduler runs inside k3s, and its
   `scheduler_*` series reach Prometheus through the `kubernetes-kubelet` job on daniel-box.

    ```bash
    uv run python scripts/diagnostics/probe.py metric 'homelab:scheduler_cache_pod_gap'
    uv run python scripts/diagnostics/probe.py metric 'scheduler_cache_size'
    ```

    The gap moves a few pods either way from scrape skew. A gap of tens of pods, or
    `type="assumed_pods"` above 0 for minutes, means the cache holds pods the API does not.
    Both read 0 throughout the 2026-12-06 outage, so there the cache held the right pods and
    the excess sat in the requests it summed for the node, not in its pod list.

1. List the node's pods by phase, and the pods it held before the reboot:

    ```bash
    kubectl get pods -A \
      --field-selector spec.nodeName=daniel-box,status.phase=Succeeded \
      -o custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,OWNER:.metadata.ownerReferences[0].kind
    ```

    A `ReplicaSet` row is a shutdown tombstone. `Job` rows are finished Jobs, and they stay.

    On 2026-12-06 the phantom matched the pods bound to daniel-box before the reboot. The
    93 Running pods requested 7.0 cores, so the scheduler counted at least 9.0 cores more.
    The 174 `Succeeded` shutdown tombstones requested 7.3 cores. 28 more pre-reboot pods,
    already marked for deletion, requested about 2.4 cores until the kubelet deleted them at
    20:45:09. Together they come to 9.7 cores. Nothing else on the node comes close.

1. Dump every pod's allocated resources:

    ```bash
    kubectl get pods -A -o json > pods-allocated.json
    ```

    Compare `status.containerStatuses[].allocatedResources` with each container's
    `resources.requests`.

1. Ask the operator to copy the kubelet's allocation checkpoints on the refusing node. The
   files are root-only, and `rootq` cannot read them:

    ```bash
    sudo cp /var/lib/kubelet/allocated_pods_state /var/lib/kubelet/actuated_pods_state ~/
    ```

To recover, clear the tombstones before anyone restarts k3s. A k3s restart restarts the
kubelet as well as the scheduler. At start-up the kubelet admits the node's pods in creation
order, so a pod that comes after a large pre-reboot set can be refused.

1. Read the reaper's last run. `failed-pod-reaper` deletes `Succeeded` ReplicaSet pods every
   15 minutes, and it schedules on daniel-server while daniel-box refuses pods:

    ```bash
    kubectl -n homelab get jobs -l app=failed-pod-reaper --sort-by=.status.startTime
    ```

1. Once the capture step's pod listing shows no `ReplicaSet` row, wait 5 minutes for
   the next `crowdsec-home-ips` run and check whether it schedules.
1. If it still does not schedule, ask the operator to restart k3s on the node
   (**operator-only**):

    ```bash
    sudo systemctl restart k3s
    ```

    On 2026-12-06 the API held 14.2 cores of Running and `Succeeded` requests on daniel-box at
    21:33. Without the tombstones it would have held 7.0 cores. That restart refused about 25
    running pods with `OutOfcpu` and `used: 15970`. That count exceeds even the 14.2 cores, by
    about 1.8, and the excess is unexplained.

Only a capture at the next occurrence can prove the cause. History cannot, because the
k3s journal and the audit log both have a gap from 20:20 to 20:45 on 2026-12-06.

## Image pulls through zot

### `GhcrMirrorPullFailed`

The `ghcr-mirror-pull` check on a node has failed for 45 minutes. The node-exporter sidecar
GETs nut's manifest through zot, under its `ghcr/` prefix, every 600 seconds. containerd falls
back to GHCR past a broken zot, so nothing breaks until a WAN outage, when nut cannot
cold-start.

- The check makes two GETs. The first fetches nut's manifest by tag and reads its digest from
  `Docker-Content-Digest`. The second fetches it by that digest, with one `Accept` line per
  manifest type and the served type last, as containerd's pulls do.
- Either GET failed in one of three ways: the endpoint refused it, it timed out, or it answered
  an error. The check also fails when the tag answer names no digest, and when the
  `nut-ghcr-mirror-probe` ConfigMap names no tag.
- A tag GET that passes beside a digest GET that answers 404 means the mirror honours only the
  first `Accept` line. containerd's digest pulls then skip the LAN cache.
- Read the `ghcr-mirror-pull` container log of the node-exporter pod on the alert's `origin`
  node.
- Then read zot's pod and log, its NetworkPolicy and the node's `registries.yaml`.

## GitHub checks

### `GitHubRulesetDrift`

The `github-ruleset-drift` check found a live GitHub ruleset or repository setting that differs
from the values `hosts/components/github-checks/defaults/main.yml` declares, or could not read one.

- The check compares each ruleset's required status contexts, bypass actors, Renovate
  exclusion and agent-branch fence.
- It compares the fork approval policy, and each repo's collaborators per role, deploy key
  titles, webhook count, allowed Actions, SHA pinning, default workflow token permission and
  Actions secret names.
- A collaborator difference names only a role and a count, so read the repo's collaborator list on
  GitHub to see who changed.
- The check also fails when the repo is not public, because the rulesets then do not enforce
  the merge gate.
- `github-ruleset-drift.sh` also ends `status=down` when it cannot read GitHub. A failed read
  says nothing about the settings, so re-run the check before editing anything.
- The `github-ruleset-drift` syslog tag on daniel-box names the ruleset id or the repo, and what
  differs. The check stops at the first difference, so re-run it after a fix.
- Revert an accidental change in GitHub. For a deliberate one, update
  `hosts/components/github-checks/defaults/main.yml` to match.

### `GitHubInteractionLimitNotArmed`

`github-interaction-limit.sh` on daniel-box did not re-arm the repo's GitHub interaction limit.
The repo is open to non-collaborators until the limit is set again.

- The run ended `status=down` for one of three reasons: `gh` is not logged in for the deploy
  user, the PUT failed, or the limit read back did not match the declared one.
- Run `gh auth status` as the deploy user to check the login.
- Check the limit in the repo settings, and set it by hand if the script cannot.

### `RenovateStopped`

The `renovate-running` check found no Dependency Dashboard issue by Renovate, or one that nothing
has updated for more than 8 days. Renovate rewrites that issue on every run, so it no longer runs on
this repo. It opens no PR while it is stopped, and security updates wait too.

- `journalctl -u homelab-renovate-dashboard` on daniel-box says whether the issue is missing or how
  old it is.
- Look for an open issue by Renovate about its configuration. An invalid `renovate.json` stops every
  run until it is fixed.
- Read the last job's log on developer.mend.io, then check that the Renovate app is still installed
  on the repo.
- The alert clears within an hour of Renovate's next run.

### `RenovateLookupsFailing`

Renovate's Dependency Dashboard has named the same dependency as a failed lookup for 48 hours. The
dependency gets no update and no PR, and nothing else reports it.

- `journalctl -u homelab-renovate-dashboard` on daniel-box names each dependency.
- Check that the package or image still exists under that name in its registry. A project that moved
  needs its new name in the pin.
- A registry that asks for a login needs a rule in `renovate.json`.
- A log line that says the dashboard has no `## Detected Dependencies` means Renovate changed the
  issue's layout. Update `hosts/components/github-checks/files/renovate_dashboard.py` to match.
- A failure shorter than 48 hours raises no alert, because most are a registry's bad hour.
