---
generated_from: scripts/docs/reference/crons.py
generated_at: 2026-12-31 03:03 UTC
generated_sha: 51b13b1fd1
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/crons.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Scheduled Jobs

70 job(s) scheduled by the host packages' timers, and 20 in the cluster.

## Host timers

| Job | Schedule | Host | User | What it does | Defined in |
|---|---|---|---|---|---|
| homelab-aide-check.timer | `OnCalendar=Mon *-*-* 03:00:00` | daniel-box, daniel-server | `root` | Run the weekly AIDE check and write its verdict | `hosts/components/aide-scan/units/homelab-aide-check.timer.j2` |
| homelab-apt-autoremove.timer | `OnCalendar=Sun *-*-* 02:00:00` | daniel-box, daniel-pi0, daniel-pi5, daniel-server | `root` | Remove orphaned packages and write the apt-autoremove textfile verdict | `hosts/components/host-maintenance/component.yml` |
| homelab-apt-stamps.timer | `OnCalendar=hourly` | daniel-box, daniel-pi0, daniel-pi5, daniel-server | `root` | Check the age of Ubuntu's package list and upgrade stamps and write the apt-stamps textfile verdict | `hosts/components/unattended-upgrades/component.yml` |
| homelab-b2-retention.timer | `OnCalendar=*-*-* 7:30:00` | daniel-box | `ubuntu` | Extend the Object Lock retention of every Longhorn object in the B2 weekly bucket | `hosts/components/k3s-host-checks/component.yml` |
| homelab-backprop.timer | `OnCalendar=Mon *-*-* 23:53:00` | daniel-box | `ubuntu` | File production signal that recurs past its weekly budget as findings | `hosts/components/backprop/units/homelab-backprop.timer` |
| homelab-board-sync.timer | `OnCalendar=*-*-* *:47:00` | daniel-box | `ubuntu` | Resync the Project board with every open issue's state and labels | `hosts/components/board-sync/units/homelab-board-sync.timer` |
| homelab-builder.timer | `OnBootSec=2min, OnUnitActiveSec=1min` | daniel-box | `homelab-builder` | Homelab host-package builder (stages packages from the newest green master commit) | `hosts/components/builder/units/homelab-builder.timer` |
| homelab-checkout-sync.timer | `OnBootSec=10min, OnUnitActiveSec=10min` | daniel-box, daniel-server | `ubuntu` | Fast-forward the primary checkout to the newest green master commit | `hosts/components/checkout-sync/units/homelab-checkout-sync.timer.j2` |
| homelab-claude-agent-browser.timer | `OnBootSec=10min, OnUnitInactiveSec=6h` | daniel-box, daniel-server | `claude` | Give the claude agent user its homelab-ui browser, or take it back | `hosts/components/claude-code/units/homelab-claude-agent-browser.timer` |
| homelab-claude-cgroup-metrics.timer | `OnBootSec=30s, OnUnitActiveSec=30s` | daniel-box, daniel-server | `root` | Write claude-rc.service / user-1000.slice cgroup counters for node-exporter's textfile collector | `hosts/components/claude-code/templates/claude-cgroup-metrics.timer.j2` |
| homelab-claude-clone-sync.timer | `OnBootSec=10min, OnUnitActiveSec=15min` | daniel-box, daniel-server | `claude` | Fast-forward the claude agent user's clone to origin's master | `hosts/components/claude-code/templates/claude-clone-sync.timer.j2` |
| homelab-claude-config-render.timer | `OnCalendar=*-*-* *:11/15:00` | daniel-box | `claude-triage-render` | Render the unattended sessions' Claude Code config from the verified dotfiles tag | `hosts/components/claude-code/component.yml` |
| homelab-claude-dotfiles-mirror.timer | `OnCalendar=*-*-* *:07/15:00` | daniel-box | `root` | Mirror the dotfiles repo and record the newest tag the operator signed | `hosts/components/claude-code/component.yml` |
| homelab-claude-dotfiles-sync.timer | `OnBootSec=10min, OnUnitActiveSec=15min` | daniel-box, daniel-server | `claude` | Apply the operator's dotfiles to the claude agent user | `hosts/components/claude-code/templates/claude-dotfiles-sync.timer.j2` |
| homelab-claude-fanout-server-lander.timer | `OnBootSec=5min, OnUnitActiveSec=10min` | daniel-box | `ubuntu` | Rule on the open PRs of finished daniel-server fan-out batches, and clean landed ones | `hosts/components/claude-code/templates/claude-fanout-server-lander.timer.j2` |
| homelab-claude-guardrail-ack.timer | `OnCalendar=*-*-* *:02/5:00` | daniel-box, daniel-server | `root` | Post the Claude Code guardrail changes that nothing merged explains | `hosts/components/claude-code/component.yml` |
| homelab-claude-guardrail-audit.timer | `OnCalendar=*-*-* *:00/5:00` | daniel-box, daniel-server | `root` | Load the audit watches on Claude Code's guardrail paths and record the verdict | `hosts/components/claude-code/component.yml` |
| homelab-claude-memory-sync.timer | `OnBootSec=5min, OnUnitActiveSec=15min` | daniel-box | `ubuntu` | Copy the Claude memory store from daniel-box to daniel-server | `hosts/components/claude-code/templates/claude-memory-sync.timer.j2` |
| homelab-claude-otel-health.timer | `OnCalendar=*-*-* *:00/10:00` | daniel-box | `ubuntu` | Check that the OTLP receiver's loopback door is open and record the verdict | `hosts/components/claude-code/component.yml` |
| homelab-claude-pipeline-timeline.timer | `OnBootSec=15min, OnUnitActiveSec=1440min` | daniel-box | `ubuntu` | Snapshot the per-PR pipeline timeline before its journal inputs rotate | `hosts/components/claude-code/templates/claude-pipeline-timeline.timer.j2` |
| homelab-claude-rc-restart.timer | `OnCalendar=weekly` | daniel-box, daniel-server (no enable link) | `root` | Restart the Claude Code Remote Control host to adopt a background auto-update | `hosts/components/claude-code/templates/claude-rc-restart.timer.j2` |
| homelab-claude-triage-poll.timer | `OnBootSec=5min, OnUnitActiveSec=2min` | daniel-box | `claude-triage-ctl` | Poll Prometheus's ALERTS and start triage for alerts that just started firing | `hosts/components/claude-code/templates/claude-triage-poll.timer.j2` |
| homelab-claude-update.timer | `OnCalendar=Sun *-*-* 09:30:00 UTC` | daniel-box | `ubuntu` | Update Claude Code and write the claude-update textfile verdict | `hosts/components/claude-code/component.yml` |
| homelab-claude-update.timer | `OnCalendar=Sun *-*-* 11:30:00 UTC` | daniel-server | `ubuntu` | Update Claude Code and write the claude-update textfile verdict | `hosts/components/claude-code/component.yml` |
| homelab-claude-worktree-sweep.timer | `OnBootSec=1h, OnUnitActiveSec=10080min` | daniel-box, daniel-server | `claude` | Remove the claude agent user's merged worktrees, repair its git object store | `hosts/components/claude-code/templates/claude-worktree-sweep.timer.j2` |
| homelab-crowdsec-probe.timer | `OnBootSec=1min, OnUnitActiveSec=1min` | daniel-pi0 | `ubuntu` | Probe the edge VIP from daniel-pi0 for crowdsec's off-cluster verify | `hosts/components/crowdsec-probe/units/homelab-crowdsec-probe.timer` |
| homelab-disk-health.timer | `OnCalendar=*:00/10` | daniel-box | `ubuntu` | Check the root disk's headroom and report the verdict | `hosts/components/k3s-host-checks/component.yml` |
| homelab-docs-refresh.timer | `OnCalendar=*-*-* 06,18:17:00` | daniel-box | `ubuntu` | Regenerate the docs, rebuild the site and publish the diff through a PR | `hosts/components/docs-refresh/component.yml` |
| homelab-dpkg-purge.timer | `OnCalendar=Sun *-*-* 02:15:00` | daniel-box, daniel-pi0, daniel-pi5, daniel-server | `root` | Purge the config remnants of removed packages and write the dpkg-purge textfile verdict | `hosts/components/host-maintenance/component.yml` |
| homelab-etcd-restore-drill.timer | `OnCalendar=Mon *-*-* 10:20:00` | daniel-box | `root` | Prove the off-box etcd snapshots can be listed | `hosts/components/k3s-host-checks/component.yml` |
| homelab-etcd-restore-drill.timer | `OnCalendar=*-*-01 11:20:00` | daniel-server | `root` | Full etcd restore drill in a throwaway guest | `hosts/components/hypervisor/component.yml` |
| homelab-etcd-token-drift.timer | `OnCalendar=*-*-* 2:45:00` | daniel-box | `root` | Compare the cluster token with the operator's stamp and report the verdict | `hosts/components/k3s-host-checks/component.yml` |
| homelab-firmware-update.timer | `OnCalendar=Sun *-*-* 07:00:00` | daniel-box | `root` | Stage firmware updates with fwupdmgr and write the firmware-update textfile verdict | `hosts/components/host-maintenance/component.yml` |
| homelab-github-interaction-limit.timer | `OnCalendar=*-*-* 06:50:00` | daniel-box | `root` | GitHub interaction-limit re-arm (textfile verdict) | `hosts/components/github-checks/units/homelab-github-interaction-limit.timer.j2` |
| homelab-github-ruleset-drift.timer | `OnCalendar=*-*-* 06:40:00` | daniel-box | `root` | GitHub ruleset drift check (textfile verdict) | `hosts/components/github-checks/units/homelab-github-ruleset-drift.timer.j2` |
| homelab-host-pod-egress-check.timer | `OnCalendar=*-*-* *:41:00` | daniel-box, daniel-server | `root` | Log new entries of table inet host_pod_egress and check that it is loaded | `hosts/components/host-pod-egress/component.yml` |
| homelab-k3s-restart.timer | `OnCalendar=Mon..Fri *-*-02..31 11:32:00` | daniel-box | `root` | Restart k3s.service once for a changed k3s configuration, behind the gates | `hosts/components/k3s-restart/units/homelab-k3s-restart.timer.j2` |
| homelab-kernel-upgrade.timer | `OnCalendar=Sun *-*-* 06:00:00 UTC` | daniel-pi0 | `root` | Install the Pi's kernel upgrades in the Sunday maintenance window | `hosts/components/pi-tuning/units/homelab-kernel-upgrade.timer.j2` |
| homelab-kubelet-shutdown-lock.timer | `OnCalendar=*:0/5` | daniel-box | `root` | Check that kubelet holds its shutdown delay lock and write the textfile verdict | `hosts/components/k3s-server/component.yml` |
| homelab-kubelet-shutdown-lock.timer | `OnCalendar=*:0/5` | daniel-pi5 | `root` | Check that kubelet holds its shutdown delay lock and write the textfile verdict | `hosts/daniel-pi5/package.yml` |
| homelab-kubelet-shutdown-lock.timer | `OnCalendar=*:0/5` | daniel-server | `root` | Check that kubelet holds its shutdown delay lock and write the textfile verdict | `hosts/daniel-server/package.yml` |
| homelab-log2ram-hold.timer | `OnCalendar=*-*-* 05:05:00` | daniel-pi0 | `root` | Hold the log2ram package until a planned upgrade | `hosts/components/pi-tuning/units/homelab-log2ram-hold.timer` |
| homelab-longhorn-backup-health.timer | `OnCalendar=*:00/10` | daniel-box | `ubuntu` | Read the Longhorn backup plane and report the verdict | `hosts/components/k3s-host-checks/component.yml` |
| homelab-pi-audit-health.timer | `OnCalendar=*:0/5` | daniel-pi0 | `ubuntu` | Write whether the Pi's auditd is writing its log for Prometheus | `hosts/components/pi-heartbeats/component.yml` |
| homelab-pi-gz-integrity.timer | `OnCalendar=*-*-* 01:40:00, OnActiveSec=1min` | daniel-pi0 | `ubuntu` | Check every rotated log on the Pi with gzip -t | `hosts/components/pi-heartbeats/units/homelab-pi-gz-integrity.timer` |
| homelab-pi-journal-warnings.timer | `OnCalendar=*:*:00` | daniel-pi0 | `ubuntu` | Copy the Pi journal's warning-and-above lines to the log homelab-log-forwarder ships | `hosts/components/pi-heartbeats/component.yml` |
| homelab-pi-power-wake.timer | `OnCalendar=*:*:30` | daniel-pi0 | `ubuntu` | Wake the k3s nodes once mains is back after a power-loss shutdown | `hosts/components/pi-power-wake/component.yml` |
| homelab-pi-sd-health.timer | `OnCalendar=*:0/5` | daniel-pi0 | `ubuntu` | Write the Pi's SD-card health verdict for Prometheus | `hosts/components/pi-heartbeats/component.yml` |
| homelab-pi-watchdog-health.timer | `OnCalendar=*:0/5` | daniel-pi0 | `ubuntu` | Write the state of the Pi's watchdog daemon for Prometheus | `hosts/components/pi-heartbeats/component.yml` |
| homelab-pi-wireguard-check.timer | `OnCalendar=*:2/5` | daniel-pi0 | `root` | Compare the backup VPN's config with the running interface | `hosts/components/pi-wireguard/component.yml` |
| homelab-promote-window-end.timer | `OnCalendar=Sun *-*-* 08:15:00 UTC` | daniel-box | `ubuntu` | Dispatch promote for master's newest green commit when the no-promotion window ends | `hosts/components/promote-window-end/units/homelab-promote-window-end.timer.j2` |
| homelab-reboot.timer | `OnCalendar=Sun *-*-* 07:30:00 UTC` | daniel-box, daniel-pi0, daniel-server | `root` | Ping the weekly-reboot check and reboot this host, inside its weekly slot | `hosts/components/host-maintenance/units/homelab-reboot.timer.j2` |
| homelab-reboot.timer | `OnCalendar=Sun *-*-* 09:30:00 UTC` | daniel-pi5 | `root` | Ping the weekly-reboot check and reboot this host, inside its weekly slot | `hosts/components/host-maintenance/units/homelab-reboot.timer.j2` |
| homelab-renovate-agent.timer | `OnCalendar=*-*-* 08:30:00 UTC` | daniel-box | `renovate-agent-ctl` | Unattended Renovate agent (one headless Claude session over the open Renovate PRs) | `hosts/components/renovate-agent/templates/homelab-renovate-agent.timer.j2` |
| homelab-renovate-dashboard.timer | `OnCalendar=*-*-* *:52:00` | daniel-box | `ubuntu` | Judge Renovate from its Dependency Dashboard (textfile verdicts) | `hosts/components/github-checks/units/homelab-renovate-dashboard.timer.j2` |
| homelab-rkhunter-check.timer | `OnCalendar=Wed *-*-* 02:00:00` | daniel-box, daniel-pi0, daniel-pi5, daniel-server | `root` | Run the weekly rkhunter scan and write its verdict | `hosts/components/integrity-scans/units/homelab-rkhunter-check.timer.j2` |
| homelab-sd-card-health.timer | `OnCalendar=*:0/5` | daniel-pi5 | `ubuntu` | Read the SD card's filesystem error count for Prometheus | `hosts/components/sd-card-health/component.yml` |
| homelab-secret-rotation-audit.timer | `OnCalendar=*-*-* 08:30:00` | daniel-box | `ubuntu` | Daily secret rotation audit | `hosts/components/secret-rotation/units/homelab-secret-rotation-audit.timer.j2` |
| homelab-sync-artifacts.timer | `OnCalendar=*-*-* *:00/5:00` | daniel-box | `ubuntu` | Pull every peer's Claude artifacts onto this host and push the star list back | `hosts/components/claude-code/component.yml` |
| homelab-systemd-units.timer | `OnCalendar=*:0/5` | daniel-box, daniel-pi0, daniel-pi5, daniel-server | `root` | Count failed system units and write the systemd-units textfile verdict | `hosts/components/host-maintenance/component.yml` |
| homelab-ucf-dist.timer | `OnCalendar=hourly` | daniel-box, daniel-pi0, daniel-pi5, daniel-server | `root` | Count the pending \*.ucf-dist and \*.dpkg-dist copies under /etc and write the ucf-dist textfile verdict | `hosts/components/host-maintenance/component.yml` |
| homelab-updater-poll.timer | `OnBootSec=15min, OnUnitActiveSec=1min` | daniel-box, daniel-pi0, daniel-pi5, daniel-server | `root` | Start homelab-updater when the builder publishes a newer host package | `hosts/components/updater-poll/units/homelab-updater-poll.timer.j2` |
| homelab-updater.timer | `OnBootSec=5min, OnUnitActiveSec=5min` | daniel-box, daniel-pi5, daniel-server | `root` | Install the newest homelab packages and reconcile this host | `hosts/packages/homelab-updater/package.yml` |
| homelab-updater.timer | `OnCalendar=*-*-* 03:05:00` | daniel-pi0 | `root` | Install the newest homelab packages and reconcile this host | `hosts/packages/homelab-updater/package.yml` |
| homelab-ups-watchdog.timer | `OnCalendar=*:0/10` | daniel-box, daniel-server | `root` | Check that this host's upsmon reaches upsd and write the verdict to its textfile | `hosts/components/nut-secondary/component.yml` |
| homelab-wifi-standby.timer | `OnCalendar=*:0/1` | daniel-box | `root` | Hold wlp4s0 ready to take over from eno1 | `hosts/components/wifi-standby/component.yml` |
| homelab-wired-gateway.timer | `OnCalendar=*:0/1` | daniel-box | `root` | Check that the LAN gateway answers over eno1 and write the textfile verdict | `hosts/components/k3s-server/component.yml` |
| homelab-wired-gateway.timer | `OnCalendar=*:0/1` | daniel-pi5 | `root` | Check that the LAN gateway answers over eth0 and write the textfile verdict | `hosts/daniel-pi5/package.yml` |
| homelab-wired-gateway.timer | `OnCalendar=*:0/1` | daniel-server | `root` | Check that the LAN gateway answers over enp88s0 and write the textfile verdict | `hosts/daniel-server/package.yml` |
| homelab-worktree-sweep.timer | `OnCalendar=Sun *-*-* 08:20:00` | daniel-box, daniel-server | `ubuntu` | Remove merged worktrees, repair the git object store and prune the uv cache | `hosts/components/worktree-sweep/component.yml` |

A timer's schedule shows its triggers as systemd reads them, each host's drop-ins applied. A host marked `(no enable link)` receives the unit and does not arm it.

## Cluster jobs

| Job | Schedule | Namespace | Kind | Defined in |
|---|---|---|---|---|
| configarr | `30 4 * * *` (America/Chicago) | homelab | CronJob | `k8s/roles/configarr/builder.py` |
| crowdsec-home-ips | `*/5 * * * *` | homelab | CronJob | `k8s/roles/crowdsec/builder.py` |
| daily-backup | `30 3 * * *` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| failed-pod-reaper | `*/15 * * * *` | homelab | CronJob | `k8s/roles/failed-pod-reaper/builder.py` |
| failed-pod-reaper-addons | `*/15 * * * *` | kube-system | CronJob | `k8s/roles/failed-pod-reaper/builder.py` |
| karakeep-archive-pruner | `15 5 * * *` (America/Chicago) | homelab | CronJob | `k8s/roles/karakeep/builder.py` |
| longhorn-reconcile | `17 * * * *` | longhorn-system | CronJob | `k8s/roles/longhorn-reconcile/builder.py` |
| longhorn-restore-drill | `10 12,14 * * *` | homelab | CronJob | `k8s/roles/longhorn-restore-drill/builder.py` |
| longhorn-seed | `47 * * * *` | longhorn-system | CronJob | `k8s/roles/longhorn-seed/builder.py` |
| n8n-export | `0 2 * * *` | homelab | CronJob | `k8s/roles/n8n/builder.py` |
| prowlarr-app-keys | `23 * * * *` | homelab | CronJob | `k8s/roles/prowlarr/builder.py` |
| trim | `10 6 * * *` | longhorn-system | Longhorn `filesystem-trim` | `k8s/roles/longhorn-backup/builder.py` |
| weekly-backup-d0 | `30 4 * * 0` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| weekly-backup-d1 | `30 4 * * 1` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| weekly-backup-d2 | `30 4 * * 2` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| weekly-backup-d3 | `30 4 * * 3` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| weekly-backup-d4 | `30 4 * * 4` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| weekly-backup-d5 | `30 4 * * 5` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| weekly-backup-d6 | `30 4 * * 6` | longhorn-system | Longhorn `backup` | `k8s/roles/longhorn-backup/builder.py` |
| zot-tagger | `*/10 * * * *` | homelab | CronJob | `k8s/roles/zot/builder.py` |

A schedule is in UTC unless its cell names another time zone.
