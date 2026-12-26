# k3s node plane: the backup crons' derivations and the measured incidents

Working-out moved off the k3s setup role's `CLAUDE.md` (#2997, deleted by H7.55b), which a session read on every
touch of the node plane. daniel-box's host package ships the node plane's units, in the
`k3s-host-checks` and `k3s-server` components. This page keeps the restore drill's two waivers and
its retry bound, the cron-evidence checks that make a `logger` line evidence at all, and the four
incidents behind the deleted role doc's `## Notable`.

## The restore drill's waivers and its retry bound

The drill restores the newest backup of one eligible volume into a new volume, mounts it in a
throwaway pod, checks the data is real, and tears everything down. Three refinements bound it.

**An operator pin drills one volume without disturbing the rotation** (#2183). The drill is the
CronJob `longhorn-restore-drill` in `homelab` since H2.3d (`k8s/roles/longhorn-restore-drill/`),
and it runs on its schedule since H2.3e. A hand run is **operator-only**, because the agent's
kubeconfig cannot create a Job, and it runs outside the 02:10 and 04:10 UTC slots. A plain run creates a Job
from the CronJob:

```bash
kubectl -n homelab create job --from=cronjob/longhorn-restore-drill longhorn-restore-drill-manual-1
```

A pinned run sets `RESTORE_DRILL_PIN` in the container, which `create job` cannot do. Render the
Job with `--dry-run=client -o json`, add the variable with `jq`, and create it:

```bash
kubectl -n homelab create job --from=cronjob/longhorn-restore-drill longhorn-restore-drill-pin-1 \
  --dry-run=client -o json \
  | jq '.spec.template.spec.containers[0].env += [{"name":"RESTORE_DRILL_PIN","value":"<pvc>"}]' \
  | kubectl create -f -
```

A hand run stamps the `success.<pvc>` key but not `last-success`, so it proves the volume without
hiding a dead nightly run from check 7, and it leaves the published candidate list whole so check
8's coverage window keeps its size. Backdating an `attempts.<pvc>` key to steer the rotation is no
longer the way in. The evidence is the pod log, read with
`probe.py loki-query '{container="longhorn-restore-drill"}'`.

**A volume whose content is legitimately empty is declared, and the declaration is bounded by
size** (#2393). The name goes in
`k8s/roles/longhorn-restore-drill/defaults/main.yml:k3s_longhorn_restore_drill_empty_ok_pvcs`, and the
drill waives its two content assertions for that name — everything else it proves for that volume
it still proves. n8n-files restored to `files=0` on 2026-08-30, could not be re-drilled for
another rotation, and check 8 paged `not restore-proven in 31d`. The name is not enough on its
own: the waiver holds only while the source volume's `status.actualSize` stays under
`k8s/roles/longhorn-restore-drill/defaults/main.yml:k3s_longhorn_restore_drill_empty_ok_max_actual_bytes`.
By name alone it applied whatever the volume held, and nothing else in the drill compares restored
content with the source, so once n8n-files starts holding data an empty restore would still have
stamped success and check 8 would still have read it as restore-proven. Over the ceiling the
waiver is withheld rather than the run failed, so a declared volume that has filled up and
restores correctly passes on the ordinary assertions.

**A failed attempt is re-drilled on the next run, once per failure** (#2270). Selection is
least recently attempted and the attempt stamp is refreshed whatever the outcome, so before this a
failed volume waited a full 26-night cycle against check 8's 31-day window and paged first. The
bound is the `retries.<pvc>` key, stamped with the attempt: a volume that fails its retry waits
for its own rotation slot, so a permanently broken volume costs two runs a cycle rather than
every run. `LonghornRestoreTestFailed` pages that volume. It reads the `failing.<pvc>` key, the
first retry since the volume's last pass, because each later retry overwrites `retries.<pvc>`.

**The drill's state is the ConfigMap `longhorn-restore-drill-stamps`, not a host directory**
(H2.3c). The script reads it once per run and writes each stamp with a merge `patch`. It runs as
the `longhorn-restore-drill` ServiceAccount, whose Role grants `get` and `patch` on that one
ConfigMap. The one-time import of `/var/lib/longhorn-restore-drill` left with the move to the
CronJob (H2.3d), because a pod cannot see the directory. A ConfigMap that does not exist fails the
run with `stamp ConfigMap absent`, and a failed patch fails it before the restore starts. The
script traps TERM and INT to run its cleanup through the exit, so the kubelet's SIGTERM at the
Job's deadline removes the Volume, PV, PVC and probe pod of the restore. A run that a SIGKILL ends
first leaves those objects, and the next run sweeps them. Its `mktemp` template
ends in `XXXXXX` because busybox's `mktemp` rejects a suffix, and `alpine/k8s` ships busybox. The key table
is in `docs/recovery/longhorn-disaster-recovery.md`.

Eligibility is the `recurring-job-group.longhorn.io/*` label, with the `no-backup` group excluded
by name. The volume is chosen least recently attempted, not least recently succeeded, so one
permanently broken volume cannot starve the rest.

## The trim and the B2 Object Lock sweep are evidence only because two checks read them

Checks 9 and 10 of `longhorn-backup-health.sh` read what the filesystem trim and the B2
Object Lock sweep reported, and whether each still runs (#2418, #2443). The drill's lines are
the pod log of its CronJob since H2.3d, and check 7 reads its stamp instead. Before check 9 the
trim's own comment claimed "a cron mail or a Kuma push notices" a failure: no such push existed,
and the cron mail lands in `/var/mail/ubuntu`, which held 5,678 unread messages on 2026-09-24.

Each check below reports a `down` verdict. The script writes that verdict to
`longhorn-backup-health.prom` as `homelab_check_success 0`, and the Prometheus rule
`LonghornBackupHealthFailed` reads it. The script also writes one
`homelab_check_detail{detail="<class>"}` series per problem class, a slug naming the check
section, such as `tier-coverage` or `etcd-s3`. The rule fires once per class, so a second
problem during a red window opens its own alert. A red verdict with no class, such as a crashed
reader, fires the rule's bare arm. The `failed-restore` class is the exception:
`LonghornRestoreTestFailed` pages it, once per volume, from
`homelab_restore_failed_days_left{volume="<pvc>"}`.

**The trim is Longhorn's `trim` RecurringJob since H2.2c, so its evidence is the cluster's.**
The `longhorn-backup` role declares the job, and Longhorn runs it from a CronJob of the same name
in `longhorn-system`. Check 9 reads the newest Job's pod log, from the one
`kubectl logs -l recurring-job.longhorn.io` read check 11 also uses. It reports `down` on a
per-volume failure line, because longhorn-manager can log a failed volume and still finish the
Job as succeeded. It also reports `down` on a Job whose `Failed` condition is set. Check 10 reads
the CronJob and reports `down` on an absent or suspended CronJob, or on one whose last scheduled
run is older than one period of its own `spec.schedule` plus 2 hours. The period comes from the
live schedule, so no host key restates it. The native job runs inside longhorn-manager, so a
manager that is not ready runs no trim at all, and check 10 then sees the missed run.

**The B2 Object Lock sweep is a host timer, so its evidence is the journal.** Check 9 reports
`down` on a `FAILED` line from `b2-retention` anywhere in
`hosts/components/k3s-host-checks/defaults/main.yml:k3s_longhorn_cron_evidence_window_hours`.
Check 10 reports `down` when the window holds no line a completed run writes: the timer
removed, or the run itself dying part-way. It judges on the summary line the sweep ends every
completed run with (#2545), so a run that logged a traceback and exited non-zero does not read
as alive. It stays quiet in the three cases that produce silence legitimately: a window shorter
than the 24h timer period, a host without the timer (it is gated on `has_repo_checkout`), and a
timer installed less than one window ago.

**Check 10 tells "fired and failed" from "stopped firing" with a fire stamp** (#3677).
`initial_setup` hardens `/etc/cron.d` to 0700 root, so the `sys_user` this check runs as can
never stat a cron's entry there. The sweep's service touches a stamp under
`k3s_cron_fired_stamp_dir` before its job runs, and the shim exports the stamp path. A stamp
inside the window means the cron fired and its run did not complete, and the message points at
the cron's journal tag. A stale or missing stamp means the cron has not fired. The message
then says that whether the entry is still installed needs root to check.

Every matched line is matched as written, so a reworded line means changing `_TRIM_FAILURE_RE`
or the tag's `CRON_LINES` entry in `scripts/lib/longhorn_lib/longhorn_cron_evidence_logic.py`
in the same edit. The trim's shapes come from longhorn-manager's `app/recurringjob/volume.go`,
so a Longhorn upgrade that rewords them blinds check 9 until the regex follows. The
`b2-retention` shapes are the `extended` and `declined:` lines `run` in
`scripts/backup/b2_extend_retention.py` prints. Its `blocked:` line, for a key that cannot
extend retention, matches neither, so check 10 reports that run as not completing. The tests
`test_retention_check_is_flagged_as_not_reporting_when_the_key_cannot_extend`,
`test_retention_check_is_clean_on_a_completed_sweep` and
`test_retention_check_is_flagged_when_b2_refused_an_extension` hold to the table.

**Check 12 watches k3s's own upload, from the host's copy of its config.** It reads the newest
ready `ETCDSnapshotFile` with an S3 location, and its bound is one period of
`etcd-snapshot-schedule-cron` plus two hours. The reader takes that key and `etcd-s3` from
`/etc/rancher/k3s/config.yaml.d/50-homelab.yaml` each run, so a schedule change in the package
moves the bound with no `setup/k3s` apply. A missing file or key, a false `etcd-s3`, and a file
`sys_user` cannot read each report DOWN with their own message.

The drill stamps `ATTEMPT_DIR` on every run and `SUCCESS_DIR` only after the assertions pass;
check 7 reads those and reports `down` when the drill stops running — a drill that silently stops
looks identical to one never scheduled, which is how the hand-run drill of 2026-08-16 went
unrepeated until the cron existed.

## The read-only crons

`Longhorn backup health`, `daniel-box disk health` and the `--list-only` etcd drill read the
cluster or the bucket and write nothing to either. The Longhorn and disk checks each write
a textfile metric, such as `disk-health.prom`, that the `host-checks` rules page through
Alertmanager.

Flux's `prune: true` removes an object the
bundle stops declaring.

## k3s's own output is in `/var/log/k3s.log`, not the journal

journald stores nothing below notice on these hosts and every line k3s writes is priority info —
logrus and klog emit plain text to stderr with no `<N>` prefix, so INFO, WARN and FATA all take
the unit's `SyslogLevel=info` default. On 2026-09-09 k3s crash-looped ~3000 times over 5h08m and
the journal kept only systemd's `status=1/FAILURE` lines (#1918). Each node's host package ships
a `StandardOutput=append:` drop-in for its unit, `k3s.service` from `hosts/components/k3s-server/`
and `k3s-agent.service` from `hosts/components/k3s-agent/`, plus a `copytruncate` logrotate
stanza. It truncates because systemd holds the fd and a rename would leave the unit
writing to the rotated inode. A drop-in rather than the unit because `k3s-install.sh` rewrites the
unit file wholesale. Raising the unit's `SyslogLevel` to notice was the alternative and was
rejected: notice passes the rsyslog info filter, so every k3s line would land in `/var/log/syslog`
and ship to Loki. `hosts/tests/k3s/test_k3s_server_component.py` and
`hosts/tests/k3s/test_k3s_agent_component.py` hold the two drop-ins.

The file's warn, error and fatal lines still reach Loki, filtered, as `loki-homelab`'s
`{job="k3s"}` stream (#6177), so a crash loop's reason outlives the file's four rotations.
Alloy tails the file and drops every info line before it ships. The filter and its measured
volume are in `k8s/roles/loki-homelab/templates/config/config.alloy.j2`.

## The apiserver's OIDC authenticator can wedge for the life of the boot

Nothing pages when it does (#2749). `k3s_oidc_issuer_urls` in
`hosts/components/k3s-server/component.yml` points the apiserver at two names Authelia serves
behind Traefik, so every boot races workloads this same apiserver schedules. `oidc.go` retries the
discovery fetch every 10s, which normally makes the race free. It is not free when Traefik answers
the first fetch with a 421: the connection keeps that answer, and the apiserver never redials. The
mechanism is in the Traefik record's *Why a 421 outlives the misconfiguration that caused it*
(`docs/edge/traefik-plugins-and-startup.md`).

On 2026-09-27 the wedge left 3924 `oidc authenticator: initializing plugin` errors in
`/var/log/k3s.log` from 07:40:23Z with no success, one per issuer, so Headlamp login was dead for
5.5 hours.

**The tell is which auth still works:** client certificates and every ServiceAccount are
untouched, so kubectl, the controllers and every probe read green throughout. To recover without
restarting the control plane, close **both** sockets — `sudo ss -tnp | grep k3s-server` on
daniel-box names them, one per issuer, and healing only the VIP one leaves the public issuer's
errors running — then let the next 10s tick redial. The full sequence, the recovery caveat and the
measured error chain are in that defaults file's comment above the key.

## Both nodes pin their LAN address, because k3s binds it

k3s binds `server_ip` itself, through etcd's peer listener and the apiserver's advertise
address. A node that takes its address from DHCP cannot start k3s while the gateway's DHCP
server is down. From the 2026-10-05 23:55 reboot to 2026-10-08 21:55, an internet outage took
the gateway's DHCP with it. k3s crash-looped every ~6s on `listen tcp 10.0.0.215:2380: bind:
cannot assign requested address`, and no CronJob fired for ~70h (#3882). eno1 kept carrier
throughout: syslog has `NIC Link is Up` at 2026-10-05T23:55:15 and no `Link is Down` until
2026-10-08T21:03:41.

`tasks/static-address.yml` renders `/etc/netplan/90-homelab-static-address.yaml` on the link
`k3s_node_static_link` names. It switches DHCPv4 off on that link, pins the address and a
default route via `lan_router_ip`, sets `ignore-carrier`, and leaves IPv6 router
advertisements alone. DNS never came from the lease, because this role renders
`/etc/resolv.conf`. The template says why DHCPv4 is off rather than running alongside. The
gateway must keep the address out of its DHCP pool, since with DHCPv4 off nothing renews a
lease on it. `hosts/components/k3s-server/` ships it with `manual:systemd-networkd.service`, so
a change goes live at the next boot. To back the pin out, empty `k3s_node_static_link`. The next
package retires the file, and the link returns to the installer's DHCP at the next boot.

daniel-server pins its address too (#3891), on `enp88s0`. The gateway reserves 10.0.0.161 for
that NIC, and wlo1's DHCP route at metric 600 stays as the fallback. `ignore-carrier` keeps
the pinned metric-100 routes installed when the cable drops. By default, IPv4 still routes
over a link that has lost carrier. The same task file therefore sets
`ignore_routes_with_linkdown = 1` for both `net.ipv4.conf.<link>` and `net.ipv6.conf.<link>` in
`/etc/sysctl.d/90-homelab-static-link.conf`, so route lookups skip the link while it has no
carrier and wlo1 wins (#4510). To check it, unplug `enp88s0` and run `ip route get 1.1.1.1`,
`ip route get 10.0.0.215` and `ip -6 route get 2606:4700:4700::1111`; all three must name `wlo1`.

The IPv6 default route arrives by router advertisement, not from the pin. `systemd-networkd` gives an RA
route the link's `[DHCP] RouteMetric`, or 1024 when there is none. netplan 1.1.2 has no
`ra-overrides` metric key and writes `[DHCP]` only while a DHCP client is on. `dhcp4: false`
therefore dropped enp88s0's RA route to 1024, behind wlo1's 600, and IPv6 egress took wlo1
(#4561). The template sets `dhcp6: true` with `dhcp6-overrides: {route-metric: 100}`. That adds
no client in practice: the gateway's RA sets the M flag, so `systemd-networkd` already ran DHCPv6 on the
link. With both links up, `ip -6 route get 2606:4700:4700::1111` must name `enp88s0`.
daniel-server's package ships its pin (`hosts/components/k3s-agent/`), and a change goes live at
the next boot, because `netplan apply` would reconfigure the link an SSH session rides on. To
back the pin out there, empty `k3s_node_static_link` in its host_vars: the next package drops the
files.

## Both nodes fall back to WiFi when ethernet loses carrier

The same task file joins each node's WiFi link, named by `k3s_node_wifi_link`, to the home
network. It renders `/etc/netplan/80-homelab-wifi-fallback.yaml` from the SOPS keys
`wifi_ssid` and `wifi_password`. The link takes a DHCP address, or the static one that
`k3s_node_wifi_standby_address` names, with its routes pinned at metric 600, behind the wired
link's 100. It is `optional`, so boot does not wait for it to
associate. daniel-box uses `wlp4s0`, a MediaTek MT7922. daniel-server uses `wlo1`, an Intel
AX201. The installer's `00-installer-config-wifi.yaml` already joined `wlo1`, and the role's
file merges on top of it.

The fallback depends on the pin's `ignore_routes_with_linkdown`. Without it, the pinned routes
win with no carrier, and traffic goes nowhere. With it, both nodes keep their addresses:
`server_ip` stays on the wired link through `ignore-carrier`, and the kernel answers ARP for it
on WiFi, because `arp_ignore` is 0. A peer that re-resolves the address reaches the node over
WiFi. flannel's VXLAN device records the wired link as `dev`, but its per-peer forwarding
entries carry no interface. The kernel therefore routes the encapsulated packets through the
main table, which picks WiFi once the wired routes are skipped. This paragraph is read from
the routing tables and the forwarding entries on 2026-10-15; no unplug test has confirmed it.

Because the node stays Ready on WiFi, a pulled cable or a dead switch port causes no outage
that anything else reports. Prometheus raises `WiredLinkDown`, a critical alert that pages
Discord and email, once the link that `k3s_node_static_link` names has had no carrier, or
has been down, for 5 minutes. `docs/monitoring/alerting/alert-runbooks.md` says why it pages. The rules live in the observability role's `host-checks` group, one per node.
`scripts/dev/gen_host_rules.py` renders them from each node's `k3s_node_static_link`, so a
node that pins a new link gains its rule at the next render (#5124).

The fallback needs the wired link to lose carrier. A link that keeps carrier while the
gateway stops answering on it keeps the wired default route, so the node loses the internet
and WiFi carries nothing. On 2026-11-22 from about 01:44 to 02:00 UTC, daniel-box's I226-V
(`igc`) hit seven `NETDEV WATCHDOG: transmit queue timed out` resets on `eno1`, and the
gateway's neighbour entry on `eno1` stayed `INCOMPLETE`. The same signature appeared on
2026-10-18 and 2026-10-28, under kernels 6.8 and 7.0. daniel-server's I225-LM uses the same
driver, and it hung during the router outages of 2026-12-05 and 2026-12-18.

Each node's package turns Ethernet flow control off on its wired link, `eno1` on daniel-box and
`enp88s0` on daniel-server. The switch sends the port PAUSE frames, and a stream of them stalls
transmit while carrier stays up. The benefit is likely, not proven. daniel-box's setting went
live on 2026-11-29, and its card had not hung again by 2026-12-23. Nothing has confirmed that
PAUSE frames caused the hangs. The measure is no `igc` watchdog line for 30 days after the
change goes live on a node (#9932).

The `.link` file applies when the NIC appears, so it goes live at the first boot after the
package installs. The weekly reboot, Sunday 07:30 UTC, makes that boot happen within 7 days.
The 30 days count from that boot: the first one at which `ethtool -a <link>` reads `RX: off`.
Applying the file to the running link renegotiates it and drops carrier for a moment, on the
control-plane node or on a node that serves storage. No unattended path applies it live for
that reason. Neither file sets `WakeOnLan=`, so systemd leaves the card's own wake setting alone.

The kernel exposes no ASPM control for the port's PCIe link, so the issue's first candidate,
`l1_aspm`, cannot be set there. Each node's `homelab-wired-gateway.timer` pings `lan_router_ip`
bound to its static link every minute (`hosts/components/k3s-server/templates/wired-gateway-check.sh.j2`),
and `WiredGatewayUnreachable` pages once three minutes of runs get no reply while the link
keeps carrier.

### With the cable in, only the wired link may answer for the node's addresses

By default both links answer a broadcast ARP request, so a client can learn the WiFi card's
hardware address for an address the wired link carries. The node then replies out of the wired
link, and a new connection may never complete. On 2026-12-26 a Windows computer on WiFi could not
open SSH to daniel-box for this reason. daniel-pi and daniel-server held the right address at the
time, so a check from one host proves little.

Three things teach the wrong address:

- **The kernel** answers for `server_ip` on both links, because `arp_ignore` and `arp_filter` are 0.
- **MetalLB's speaker** answers for the VIPs on every link that is up. No kernel setting reaches it.
- **The node's own traffic to the router.** The WiFi lease adds a /32 route to the router, which
  beats the wired /24 at any metric. The node's ARP request for the router then goes out over WiFi
  with `server_ip` as its sender, and every device on the LAN hears it.

`k3s_node_wifi_standby_address` closes all three on the node that sets it, and keeps the failover.
`hosts/components/wifi-standby/CLAUDE.md` explains how. An unset node keeps the behaviour above.

A VM running daniel-box's kernel and `systemd-networkd` proved the switch on 2026-12-26, with the
rendered files and a stand-in for the speaker. It covered a boot with the cable in and with it out,
a pull, a return, a restart of `systemd-networkd` and a VXLAN tunnel to a second node. The link a real WiFi card
makes was not part of it.

Two other designs were turned down. An active-backup bond renames the link that flannel, the pin,
the alerts and the `.link` file all name. A WiFi link kept down until the wire fails hides a wrong
password until the outage.

The fallback covers a failed cable, NIC or switch port on one node. It does not cover a dead
gateway, which is also the access point. A WiFi link carries a fraction of the wired
bandwidth: daniel-server's `wlo1` read a signal level of `-71 dBm` on 2026-10-15, so Longhorn replication and
media streaming slow down while it carries them.

To change the network or its password, run `secret.py set wifi_ssid` or
`secret.py set wifi_password` (**operator-only**), which reads the value from a hidden prompt,
and commit. Then run `uv run python scripts/secrets_mgmt/secret_rotation.py sync` and commit
again. Each node's package restarts `homelab-netplan-wifi.service`. To back the
fallback out, empty `k3s_node_wifi_link`: the next package drops the file.

To check the fallback, unplug the node's cable and confirm three things. First, `ip route get
1.1.1.1` names the WiFi link. Second, the other node reaches `server_ip`, by `ping` and by
`kubectl get nodes` reading both `Ready`. Third, a pod on one node reaches a pod on the other.
On daniel-box, also check that a LAN client reaches the Traefik VIP. Without the standby address a
client's cached hardware address can take minutes to expire. With it, allow one minute.

To check that WiFi is silent with the cable in, compare each neighbour entry with
`cat /sys/class/net/eno1/address` on daniel-box. On daniel-pi, on daniel-server and on a WiFi
client, clear the entry, open a connection, then read `ip neigh show` (`arp -a` on Windows) for
10.0.0.215, the Traefik VIP and the Pi-hole VIP. On daniel-box, `journalctl -t wifi-standby` has no
line from the last few minutes, and `ip route get 10.0.0.1` names `eno1`.

## Two smaller traps

**Cron's PATH omits `/usr/local/bin`, where k3s lives.** Every script here sets its own PATH; a
new one that does not dies on `command -v k3s` and, if it writes its verdict before the check,
reads permanently green.

## What opens the two control-plane gates under `--tags k3s`

The maximal tag reapplies Longhorn, the backup targets, the health crons, CoreDNS and
the node config, and makes two gated tasks reachable. Each is gated, so the tag *can* take the
control plane down rather than always doing so:

- `Install the k3s server` runs the installer, which starts k3s, only when
  `k3s_installed_version` finds no binary. A moved `k3s_version` does not trigger it, because
  SUC writes the server's version (H6.3c). A changed flag does not trigger it either: the
  flags are `k3s_server_config` in `hosts/components/k3s-server/component.yml` since H6.4b,
  and `homelab-k3s-restart` restarts k3s once inside its window when they change.
- `Rotate the encryption key and re-encrypt Secrets already stored in etcd` runs `k3s
  secrets-encrypt rotate-keys` when the cluster has never reached `reencrypt_finished`, which on
  a converged cluster it has.

To see what a candidate tag selects before running it, add `--list-tasks`. A backup-target change
is a PR to the `longhorn-backup` role, which Flux applies, and the BackupTarget break-glass in
`docs/recovery/break-glass.md` covers the cases a PR cannot reach; the read-only kubeconfig is
`homelab-k3s-kubeconfig.service`'s, in daniel-box's and daniel-server's packages.

The weekly `etcd restore drill` cron is gated on `k3s_etcd_restore_drill_armed` and runs
`--list-only` on this host, because a full etcd restore cannot pass beside a live k3s. Its
`--list-only` leg also runs restore gate 3 (`runbook_gates.py etcd-restore --gate 3`) against the
snapshot it listed, so the `ETCDSnapshotFile` read the runbook depends on is exercised weekly
rather than on the day of an outage (#2420); any non-zero exit fails the drill.
