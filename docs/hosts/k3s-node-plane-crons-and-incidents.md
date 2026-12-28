# k3s Backups and Checks on the Hosts

The k3s nodes run backup and health checks outside the cluster's workloads, and daniel-box's host
package ships most of them in the `k3s-host-checks` and `k3s-server` components. This page covers
the restore drill, the checks on the backups, where k3s logs, and how the nodes keep their network.
`hosts/components/k3s-host-checks/CLAUDE.md` holds the editing rules.

## The restore drill's waivers and its retry bound

The drill restores the newest backup of one eligible volume into a new volume, mounts it in a
throwaway pod, checks the data is real, and tears everything down. It is the CronJob
`longhorn-restore-drill` in `homelab` (`k8s/roles/longhorn-restore-drill/`), and it runs twice a
day, at 12:10 and 14:10 UTC, after that day's backup jobs.

### Running it by hand

A hand run is **operator-only**, because the agent's kubeconfig cannot create a Job. Run it outside
the 12:10 and 14:10 UTC slots, and after the 04:30 UTC weekly backup, because a restore from B2
spends the download cap that backup needs. A plain run creates a Job from the CronJob:

```bash
kubectl -n homelab create job --from=cronjob/longhorn-restore-drill longhorn-restore-drill-manual-1
```

A pinned run drills one volume without disturbing the rotation. It sets `RESTORE_DRILL_PIN` in the
container, which `create job` cannot do. Render the Job with `--dry-run=client -o json`, add the
variable with `jq`, and create it:

```bash
kubectl -n homelab create job --from=cronjob/longhorn-restore-drill longhorn-restore-drill-pin-1 \
  --dry-run=client -o json \
  | jq '.spec.template.spec.containers[0].env += [{"name":"RESTORE_DRILL_PIN","value":"<pvc>"}]' \
  | kubectl create -f -
```

A hand run stamps the `success.<pvc>` key but not `last-success`. So it proves the volume without
hiding a dead scheduled run from the freshness check, and it leaves the published candidate list
whole, so the coverage check's window keeps its size. A pinned run ignores the B2 budget, and the
scheduled runs later that UTC day count it. Do not backdate an `attempts.<pvc>` key to
steer the rotation. Read the result in the pod log, with
`probe.py loki-query '{container="longhorn-restore-drill"}'`.

### How it chooses a volume

- A volume is eligible by its `recurring-job-group.longhorn.io/*` label. The `no-backup` group is
  excluded by name.
- The drill takes the volume least recently **attempted**, not least recently succeeded, so one
  broken volume cannot starve the rest.
- After the UTC day's first restore from B2, a run takes only a volume that is on R2 or that fits
  what is left of `k3s_longhorn_restore_drill_b2_daily_budget_bytes`. The day's first B2 restore
  may be larger than the budget.
- **A failed attempt is retried on the next run, once per failure.** A failed restore from B2 waits
  for the next UTC day, because B2's daily cap may be what failed it. The `retries.<pvc>` key bounds
  it: a volume that fails its retry waits for its own turn. `LonghornRestoreTestFailed` pages that
  volume. It reads the `failing.<pvc>` key, the first retry since the volume's last pass.

### A volume that is allowed to be empty

The name goes in `k3s_longhorn_restore_drill_empty_ok_pvcs`, in
`k8s/roles/longhorn-restore-drill/defaults/main.yml`. The drill then waives its two content
assertions for that volume, and checks everything else. The waiver holds only while the source
volume's `status.actualSize` stays under
`k3s_longhorn_restore_drill_empty_ok_max_actual_bytes`, in the same file. Over that ceiling the
drill withholds the waiver, so a volume that has filled up passes or fails on the ordinary
assertions. Without the ceiling, an empty restore of a filled volume would count as proven.

### Where the drill keeps its state

The state is the ConfigMap `longhorn-restore-drill-stamps`. The script reads it once per run and
writes each stamp with a merge `patch`, as the `longhorn-restore-drill` ServiceAccount, whose Role
grants `get` and `patch` on that one ConfigMap. The key table is in
`docs/recovery/longhorn-disaster-recovery.md`.

- A missing ConfigMap fails the run with `stamp ConfigMap absent`. A failed patch fails it before
  the restore starts.
- At the Job's deadline, the script catches the kubelet's SIGTERM and removes the restored
  Volume, PV, PVC and the probe pod. After a SIGKILL those objects stay, and the next run sweeps them.
- The `mktemp` template ends in `XXXXXX`, because `alpine/k8s` ships busybox, whose `mktemp`
  rejects a suffix.

## The trim and the B2 Object Lock sweep are evidence only because two checks read them

`longhorn-backup-health.sh` checks the backups every 10 minutes. It writes
`longhorn-backup-health.prom`, and the Prometheus rule `LonghornBackupHealthFailed` reads it.

- A `down` verdict writes `homelab_check_success 0`, and one
  `homelab_check_detail{detail="<class>"}` series per problem class, such as `tier-coverage` or
  `etcd-s3`.
- The rule fires once per class, so a second problem during a red window opens its own alert. A red
  verdict with no class, such as a crashed reader, fires the rule's bare arm.
- The `failed-restore` class is the exception. `LonghornRestoreTestFailed` pages it once per volume,
  from `homelab_restore_failed_days_left{volume="<pvc>"}`.

Two of its checks read what the filesystem trim and the B2 Object Lock sweep reported. One reads
the failures, and one reads whether each job still runs.

### The trim

The trim is the Longhorn `trim` RecurringJob, which the `longhorn-backup` role declares. Longhorn
runs it from a CronJob of the same name in `longhorn-system`.

- The check reads the newest Job's pod log, with `kubectl logs -l recurring-job.longhorn.io`. It
  reports `down` on a per-volume failure line, because longhorn-manager can log a failed volume and
  still finish the Job as succeeded. It also reports `down` on a Job whose `Failed` condition is
  set.
- It reports `down` on an absent or suspended CronJob, or one whose last scheduled run is older
  than one period of its `spec.schedule` plus 2 hours.
- The job runs inside longhorn-manager, so a manager that is not ready runs no trim. The missed run
  shows that.

### The Object Lock sweep

The sweep is a daily host timer, `homelab-b2-retention`, so its evidence is the journal.

- The check reports `down` on a `FAILED` line from `b2-retention` in
  `hosts/components/k3s-host-checks/defaults/main.yml:k3s_longhorn_cron_evidence_window_hours`,
  until a later sweep extends every object. Each sweep covers all of them, so a retry that
  succeeds ends the fault. A declined run extends nothing and ends nothing.
- It also reports `down` when the window holds no summary line, which every completed run ends
  with. That covers a removed timer and a run that died part-way.
- It stays quiet in three cases: a window shorter than the 24h timer period, a host without a repo
  checkout, and a timer installed less than one window ago.
- A fire stamp under `k3s_cron_fired_stamp_dir` shows whether the timer fired. The
  service touches it before the job runs. A stamp inside the window means the job ran and did not
  complete, so read `journalctl -t b2-retention`. A stale or missing stamp means the timer did not
  fire.

**A reworded log line needs its regex changed in the same edit.** Every line is matched as written,
by `_TRIM_FAILURE_RE` or the tag's `CRON_LINES` entry in
`scripts/lib/longhorn_lib/longhorn_cron_evidence_logic.py`.

- The trim's line shapes come from longhorn-manager's `app/recurringjob/volume.go`, so a Longhorn
  upgrade that rewords them blinds the check until the regex follows.
- The sweep's shapes are the `extended` and `declined:` lines that `run` in
  `scripts/backup/b2_extend_retention.py` prints. Its `blocked:` line, for a key that cannot extend
  retention, matches neither, so the check reports that run as not completing.
- The tests `test_cron_liveness_names_a_cron_that_fired_and_logged_no_completed_run`,
  `test_retention_check_is_clean_on_a_completed_sweep` and
  `test_retention_check_is_flagged_when_b2_refused_an_extension` hold to these shapes.

### The etcd upload and the drill

- One check reads k3s's own etcd upload. It takes the newest ready `ETCDSnapshotFile` with an S3
  location, and allows one period of `etcd-snapshot-schedule-cron` plus two hours. It reads that
  schedule and `etcd-s3` from `/etc/rancher/k3s/config.yaml.d/50-homelab.yaml` on every run. A
  missing file or key, a false `etcd-s3`, and an unreadable file each report DOWN with their own
  message.
- Another reports `down` when the restore drill stops running, because a drill that stopped looks
  the same as one never scheduled.

## The read-only checks

The Longhorn backup check, the disk health check and the weekly etcd drill read the cluster or the
bucket and write nothing to either. The Longhorn and disk checks write textfile metrics, such as
`disk-health.prom`, that the `host-checks` rules page through Alertmanager.

The etcd drill on daniel-box runs Monday at 10:20 with `--list-only`, because a full etcd restore
cannot pass beside a live k3s. It is armed by `k3s_etcd_restore_drill_armed`. It also runs restore
gate 3 (`runbook_gates.py etcd-restore --gate 3`) against the snapshot it listed, so the runbook's
`ETCDSnapshotFile` read is exercised every week. A failed run repeats once after a minute, and the
second result is the verdict.

## k3s's own output is in `/var/log/k3s.log`, not the journal

journald stores nothing below notice on these hosts, and every line k3s writes is priority info. So
each node's host package ships a `StandardOutput=append:` drop-in for its unit:

- `k3s.service` from `hosts/components/k3s-server/`
- `k3s-agent.service` from `hosts/components/k3s-agent/`

Each also ships a `copytruncate` logrotate stanza. systemd holds the file open, so a rename would
leave the unit writing to the rotated file. It is a drop-in because `k3s-install.sh` rewrites the
unit file. `hosts/tests/k3s/test_k3s_server_component.py` and
`hosts/tests/k3s/test_k3s_agent_component.py` hold the two drop-ins.

**Do not raise the unit's `SyslogLevel` to notice.** Every k3s line would then pass the rsyslog
filter into `/var/log/syslog` and ship to Loki.

The file's warning, error and fatal lines reach Loki as `loki-homelab`'s `{job="k3s"}` stream, so a
crash loop's reason outlives the file's four rotations. Alloy drops every info line first
(`k8s/roles/loki-homelab/templates/config/config.alloy.j2`).

## The apiserver's OIDC authenticator can wedge for the life of the boot

**Nothing pages when it does.** Headlamp login is dead, while client certificates and every
ServiceAccount keep working, so `kubectl`, the controllers and every probe read green.
`/var/log/k3s.log` repeats `oidc authenticator: initializing plugin` errors, one per issuer.

To recover without restarting the control plane, close **both** sockets, one per issuer. On
daniel-box, `sudo ss -tnp | grep k3s-server` names them: one to the ingress address on 443, and one
from the host's own IPv6 address to Cloudflare on 443. Closing only the first leaves the public
issuer's errors running. The apiserver redials on its next 10s tick.

Then confirm that the errors stop in `/var/log/k3s.log` and that a Headlamp login works. This
recovery is reasoned from the retry loop and has not been measured. Restarting k3s also works, and
is the heavier option.

The cause: `k3s_oidc_issuer_urls` in `hosts/components/k3s-server/component.yml` points the
apiserver at two names Authelia serves behind Traefik, so every boot races workloads this same
apiserver schedules. The apiserver retries every 10s, which normally wins the race. If Traefik
answers the first fetch with a 421, the connection keeps that answer and the apiserver never
redials. [When a client keeps getting a 421](../edge/traefik-plugins-and-startup.md#when-a-client-keeps-getting-a-421)
has the mechanism.

## Both nodes pin their LAN address, because k3s binds it

k3s binds `server_ip` itself, through etcd's peer listener and the apiserver's advertise address. A
node that takes its address from DHCP cannot start k3s while the gateway's DHCP server is down.

Each node's package writes `/etc/netplan/90-homelab-static-address.yaml` for the link that
`k3s_node_static_link` names in its `vars.yml`: `eno1` on daniel-box, `enp88s0` on daniel-server
and `eth0` on daniel-pi5. The file:

- switches DHCPv4 off on that link and pins the address,
- adds a default route through `lan_router_ip` at metric 100,
- sets `ignore-carrier`, so the address stays when the cable drops,
- keeps accepting IPv6 router advertisements. DNS does not come from the lease.

**The gateway must keep each pinned address out of its DHCP pool,** because nothing renews a lease
on it. The gateway reserves 10.0.0.161 for daniel-server's `enp88s0`, and `wlo1`'s DHCP route at
metric 600 stays as the fallback.

A change goes live at the next boot, because applying it live would reconfigure the link an SSH
session uses. To back the pin out, empty `k3s_node_static_link` in the host's `vars.yml`. The next
package removes the files, and the link returns to DHCP at the next boot.

Two details keep the fallback working:

- By default the kernel still routes over a link that has lost carrier. So the package sets
  `ignore_routes_with_linkdown = 1` for both `net.ipv4.conf.<link>` and `net.ipv6.conf.<link>` in
  `/etc/sysctl.d/90-homelab-static-link.conf`. To check it, unplug `enp88s0` and run
  `ip route get 1.1.1.1`, `ip route get 10.0.0.215` and `ip -6 route get 2606:4700:4700::1111`. All
  three must name `wlo1`.
- The IPv6 default route comes from router advertisements, and would get metric 1024, behind WiFi's
  600, with `dhcp4: false` alone. The file sets `dhcp6: true` with
  `dhcp6-overrides: {route-metric: 100}`. With both links up,
  `ip -6 route get 2606:4700:4700::1111` must name `enp88s0`.

## Both nodes fall back to WiFi when ethernet loses carrier

Each node's package joins its WiFi link to the home network, through
`/etc/netplan/80-homelab-wifi-fallback.yaml` and the SOPS keys `wifi_ssid` and `wifi_password`.
`k3s_node_wifi_link` names the link: `wlp4s0` on daniel-box and `wlo1` on daniel-server. The link
takes a DHCP address, or the static one that `k3s_node_wifi_standby_address` names. Its routes sit
at metric 600, behind the wired link's 100. It is `optional`, so boot does not wait for it.

The fallback depends on `ignore_routes_with_linkdown` above. Without it, the pinned routes win with
no carrier, and traffic goes nowhere. With it, both nodes keep their addresses. `server_ip` stays
on the wired link, and the kernel answers ARP for it on WiFi, because `arp_ignore` is 0. A peer
that asks for the address again reaches the node over WiFi. flannel's VXLAN forwarding entries name
no interface, so the kernel routes those packets over WiFi too.

daniel-box's cable was out for 2 minutes 11 seconds on 2026-12-27. The internet answered again after
0.18 seconds, all three nodes stayed Ready, and every scrape target at a pod address on
daniel-server stayed up. Zigbee2MQTT lost its coordinator connection at the pull and at the return,
and restarted itself in about 8 seconds each time. Nobody has pulled daniel-server's cable.

A pod's traffic to another node's own address leaves with the WiFi link's address, because flannel
masquerades it. Prometheus reaches a kubelet or a node exporter this way, and a pod reaches the API
server this way. The other nodes' firewalls admit the WiFi address on the join ports only when
`k3s_node_wifi_standby_address` declares it
(`hosts/tests/k3s/test_k3s_join_port_symmetry.py::test_a_peers_wifi_address_is_admitted_only_while_it_is_set`).
A node whose WiFi link takes a DHCP address keeps its pod network, but its peers refuse its pods'
traffic to their own addresses. daniel-server is such a node. Its WiFi routes also state the DHCP
address as their source, so while its cable is out, daniel-box refuses every new connection from it
to the API server on 6443. These points about daniel-server are read from the
rules and routes, not tested.

### What pages

- **`WiredLinkDown`** is critical and pages Discord and email once the link that
  `k3s_node_static_link` names has had no carrier, or has been down, for 5 minutes. The node stays Ready on WiFi, so nothing else reports a pulled
  cable or a dead switch port. [Alert runbooks](../monitoring/alerting/alert-runbooks.md) says what
  to do. `scripts/dev/gen_host_rules.py` renders one rule per node from `k3s_node_static_link`.
- **`WiredGatewayUnreachable`** pages once three minutes of pings to `lan_router_ip` over the wired
  link get no reply while the link keeps carrier. The fallback does not engage in that case,
  because the wired default route stays. Each node's `homelab-wired-gateway.timer` pings every
  minute (`hosts/components/k3s-server/templates/wired-gateway-check.sh.j2`).

### Network card hangs

Both nodes' `igc` network cards have hung with `NETDEV WATCHDOG: transmit queue timed out`. Each
node's package turns Ethernet flow control off on its wired link, because the switch sends the port
PAUSE frames, and a stream of them stalls transmit while carrier stays up. The benefit is likely,
not proven: nothing has confirmed that PAUSE frames caused the hangs. The measure is no `igc`
watchdog line for 30 days after the change goes live on a node.

- The `.link` file goes live at the first boot after the package installs. The weekly reboot makes
  that happen within 7 days. Count the 30 days from the first boot at which `ethtool -a <link>`
  reads `RX: off`.
- Applying the file to a running link drops carrier for a moment, so no unattended path does it.
- Neither file sets `WakeOnLan=`, so systemd leaves the card's wake setting alone.

### With the cable in, only the wired link may answer for the node's addresses

By default both links answer a broadcast ARP request, so a client can learn the WiFi card's
hardware address for an address the wired link carries. The node then replies out of the wired
link, and a new connection may never complete. A check from one host proves little, because other
hosts can hold the right address at the same time.

Three things teach the wrong address:

- **The kernel** answers for `server_ip` on both links, because `arp_ignore` and `arp_filter` are 0.
- **MetalLB's speaker** answers for the VIPs on every link that is up. No kernel setting reaches it.
- **The node's own traffic to the router.** The WiFi lease adds a /32 route to the router, which
  beats the wired /24 at any metric. The node's ARP request for the router then goes out over WiFi
  with `server_ip` as its sender, and every device on the LAN hears it.

`k3s_node_wifi_standby_address` closes all three on the node that sets it, and keeps the failover.
`hosts/components/wifi-standby/CLAUDE.md` explains how. It is empty by default, and a node that
leaves it empty keeps the behaviour above.

A VM running daniel-box's kernel and `systemd-networkd` proved the switch on 2026-12-26, with the
rendered files and a stand-in for the speaker. It covered a boot with the cable in and with it out,
a pull, a return, a restart of `systemd-networkd` and a VXLAN tunnel to a second node. The unplug
test of 2026-12-27 repeated the pull and the return on daniel-box itself. daniel-pi0 held the WiFi
card's hardware address for all six of the node's addresses while the cable was out, and the wired
card's for all six about a minute after it was back. The node then restarted cleanly with the
switch on.

### Limits, changes and checks

The fallback covers a failed cable, NIC or switch port on one node. It does not cover a dead
gateway, which is also the access point. A WiFi link carries a fraction of the wired bandwidth:
daniel-server's `wlo1` read a signal level of `-71 dBm` on 2026-10-15, so Longhorn replication and
media streaming slow down while it carries them.

To change the network or its password, run `secret.py set wifi_ssid` or
`secret.py set wifi_password` (**operator-only**), which reads the value from a hidden prompt,
and commit. Then run `uv run python scripts/secrets_mgmt/secret_rotation.py sync` and commit
again. Each node's package restarts `homelab-netplan-wifi.service`. To back the fallback out, empty
`k3s_node_wifi_link`: the next package drops the file.

To check the fallback, unplug the node's cable and confirm four things. First, `ip route get
1.1.1.1` names the WiFi link. Second, the other node reaches `server_ip`, by `ping` and by
`kubectl get nodes` reading both `Ready`. Third, a pod on one node reaches a pod on the other.
Fourth, on a node with the standby address, Prometheus's `up` stays 1 for the other nodes' kubelet,
cAdvisor and node-exporter targets. Prometheus must run on the unplugged node for that check.
On daniel-box, also check that a LAN client reaches the Traefik VIP. Without the standby address a
client's cached hardware address can take minutes to expire. With it, allow one minute.

To check that WiFi is silent with the cable in, compare each neighbour entry with
`cat /sys/class/net/eno1/address` on daniel-box. On daniel-pi0, on daniel-server and on a WiFi
client, clear the entry, open a connection, then read `ip neigh show` (`arp -a` on Windows) for
10.0.0.215, the Traefik VIP and the Pi-hole VIP. On daniel-box, `journalctl -t wifi-standby` has no
line from the last few minutes, and `ip route get 10.0.0.1` names `eno1`.

## What installs or restarts k3s

- `hosts/bootstrap-host.sh` runs the k3s installer only when the host has no k3s binary. A moved
  `k3s_version` does not reinstall it, because the system-upgrade controller upgrades the server.
- The server's flags are `k3s_server_config` in `hosts/components/k3s-server/component.yml`. When
  they change, `homelab-k3s-restart` restarts k3s once, inside its window.
- A backup-target change is a pull request to the `longhorn-backup` role, which Flux applies. The
  BackupTarget break-glass in `docs/recovery/break-glass.md` covers what a pull request cannot
  reach.
- The read-only kubeconfig comes from `homelab-k3s-kubeconfig.service`, in daniel-box's and
  daniel-server's packages.

## Why it works this way

- **2026-08-30.** `n8n-files` restored to `files=0` and paged as not restore-proven. The empty
  waiver came from it, with the size ceiling.
- **2026-09-09.** k3s crash-looped about 3000 times over 5 hours, and the journal kept only
  systemd's `status=1/FAILURE` lines. k3s writes to its own file for that reason.
- **2026-09-27.** The OIDC authenticator wedged after the weekly reboot, and Headlamp login was
  dead for 5.5 hours.
- **2026-10-05 to 2026-10-08.** An internet outage took the gateway's DHCP with it, and k3s
  crash-looped on `cannot assign requested address` for about 70 hours. The address pin came from
  it.
- **2026-11-22.** daniel-box's network card reset seven times in 16 minutes while the link kept
  carrier. `WiredGatewayUnreachable` covers that case.
- **2026-12-26.** A Windows computer on WiFi could not open SSH to daniel-box, because it had
  learned the WiFi card's hardware address.
- **An active-backup bond was turned down.** It renames the link that flannel, the pin, the alerts
  and the `.link` file all name. A WiFi link kept down until the wire fails would hide a wrong
  password until the outage.
