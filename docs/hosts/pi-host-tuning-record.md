# Raspberry Pi Tuning

daniel-pi0 is a Raspberry Pi Zero 2 W with 512 MB of RAM, of which 452 MiB is usable. It runs host
services only, outside the cluster. Its tuning fits it into that memory and spares its SD card. It
swaps into compressed RAM first, and upgrades packages once a week.

The `homelab-daniel-pi0` package ships the settings from these directories:

- `hosts/components/pi-tuning/`: memory, logs, earlyoom and package updates.
  `hosts/components/pi-tuning/CLAUDE.md` holds the rules for editing its timers and units.
- `hosts/components/hardware-watchdog/`: the chip that resets a hung board.
- `hosts/components/sd-card-health/`: the SD card's error count.
- `hosts/components/pi-log-forwarder/`: log shipping.
- `hosts/components/pi-node-exporter/`: host metrics.
- `hosts/components/pi-resolver/`: DNS.

Changes to zram, the watchdog device and the GPU split take effect at the next boot. The
weekly reboot on Sunday at 07:30 UTC applies them.

## Memory

- **GPU memory.** `gpu_mem=16` in `/boot/firmware/config.txt` gives the rest of the RAM to the
  system. The Pi has no screen.
- **zram size.** `PERCENT=100` and `ALGO=zstd` in `/etc/default/zramswap`. `PERCENT` is the
  uncompressed capacity of the device, not the RAM it costs.
- **SD swapfile.** `hosts/bootstrap-host.sh` creates a 1 GB `/swapfile` for what zram cannot hold.
  Without swap, a heavy `apt` or `dpkg` step is OOM-killed mid-transaction.

**Do not shrink `PERCENT` to reclaim RAM.** zram compresses about 4.61:1 here: 275.7 MiB sat in
62.4 MiB of RAM on 2026-08-29. Pages that do not fit go to the SD card, about 1000 times slower.

Three kernel settings in `90-homelab-pi-tuning.conf` go with it:

| Setting | Effect |
|---|---|
| `vm.swappiness=130` | The kernel compresses idle memory before it drops file cache. |
| `vm.page-cluster=0` | No swap readahead, which gives about 8 times lower swap-in latency. |
| `vm.min_free_kbytes=8192` | A larger reserve for the USB Ethernet adapter's receive buffers. |

The kernel's own reserve was 2480 KiB, and receive allocations failed with it. If they fail again,
try 16384 or a smaller receive buffer on the adapter. A reserve of 32 or 64 MiB would push the
working set into swap.

### A zram change takes a reboot

Nothing restarts `zramswap.service` on the running Pi. A restart first moves the swapped pages back,
which takes longer on this board than systemd's 90 s stop timeout. On 2026-09-18 the stop was killed
half-way, the unit read `failed`, and 150 MB of swap sat on the SD card until a reboot.

### earlyoom

earlyoom kills the largest process when available memory drops under 10%. It avoids systemd, sshd,
the dbus daemon and the watchdog. It acts on memory alone: `-s 100,100` makes its swap condition
always true. A killed dbus daemon does not come back cleanly before a reboot, and `systemctl` reaches
systemd over dbus.

**Do not add a real swap threshold.** earlyoom acts only when memory and swap are both below their
minimums. The Pi has about 1.5 GB of swap, so `-s 10` fires only after hours of SD card thrashing.

A slow swap thrash trips neither earlyoom nor the watchdog. The weekly upgrade therefore carries its
own memory ceiling ([below](#the-weekly-upgrade)).

## Logs

`/var/log` is on the SD card, as on daniel-pi5. The logs add at most about 0.3 GB a day to the 2 GB
the card takes, and they survive a power cut.

**HISTORY — Log2Ram kept `/var/log` in RAM until the restart of 2027-01-03.** The Pi had already run 11
weeks of 2026 without it, and the card's error count stayed 0. The tool and the size limits around it
caused 14 faults, so do not bring it back to spare the card.

Until that restart Log2Ram still runs. Its drop-in holds a condition that is false, so no later boot
starts it, and its stop at the shutdown syncs the logs to the card with the script at
`/usr/lib/homelab/log2ram`. That script drops `--sparse` from upstream's `rsync` calls, because
`--sparse` with `--inplace` corrupts rotated `.gz` files. Never restart `log2ram.service` by hand:
it unmounts `/var/log` under its writers.

| Log | Cap |
|---|---|
| journal | `SystemMaxUse=40M`, `SystemMaxFiles=40`, `SystemMaxFileSize=1M` |
| process accounting (`pacct`) | `rotate 3` and `size 10M`, about 27 MB at the peak |
| auditd | `max_log_file = 4`, `num_logs = 3`, 12 MB in all |

- **pacct rotates by size.** `logrotate.timer` runs hourly so that the check happens.
- **Every cap is a cap, never a disable.** `lastcomm` and `ausearch` are triage tools in
  [Security Tools](security-tools.md).

### auditd thresholds

auditd stops logging when a write finds less free space than `admin_space_left`, and only a restart
resumes it. The unit stays `active` the whole time. The packaged thresholds, 75 and 50 MB, suit a
disk. On 2026-11-13 the tmpfs had under 50 MB free for 42% of the week, its 30-day low was 13 MB,
and auditd had logged 74.9 of 283.6 hours.

| Setting | Value | Effect |
|---|---|---|
| `space_left` | `10` | Under the 30-day low. |
| `admin_space_left` | `5` | Must be the smaller number, or auditd refuses to start. |
| `admin_space_left_action` | `ROTATE` | Drops the oldest log file and keeps logging. |

`disk_full_action` and `disk_error_action` stay `SUSPEND`, so a full tmpfs still stops the log.

No alert reads whether auditd still writes. On a tmpfs that filled, it once stopped unseen; on the
card, `PiDiskFull` covers the space it needs.

## Watchdog

The BCM2835 chip resets the board when nothing refreshes it. systemd holds `/dev/watchdog` and
refreshes it, on daniel-pi0 and on daniel-pi5, through the `hardware-watchdog` component. A hung
kernel resets the board within about 16 seconds, and a hung systemd after 5 minutes. No load test
runs, because load on daniel-pi0 counts tasks blocked on the SD card, not a hang.

**Keep both timeouts at exactly 300 seconds.** The driver writes the timeout to the chip modulo 16,
and the kernel refreshes the chip every 8 seconds. 300 leaves 12 seconds. 120 and 600 leave 8, which
is a race, and 240 and 900 leave 0 and 4, which reset the board in a loop. systemd's own default for
`RebootWatchdogSec` is 600, so the component sets that one too.
`hosts/lib/tests/components/test_hardware_watchdog_component.py::test_the_chip_outlasts_the_kernels_refresh_on_each_pi`
holds the rule.

To check it on a Pi, run `cat /sys/class/watchdog/watchdog0/state`, which prints `active`, and the
same for `timeout`, which prints `300`. daniel-pi0 also needs `dtparam=watchdog=on` in `config.txt`.

## Package updates

Each apt timer runs at one quiet time, up to 10 minutes late. Ubuntu's default fires the update
twice a day at any hour, and each run is a burst this host cannot spare.

The drop-ins `apt-daily-quiet-hour.conf` and `apt-daily-upgrade-quiet-hour.conf` in
`hosts/components/pi-tuning/templates/` set the two times.

Separately, `homelab-updater` installs the homelab packages whenever a new version is published.

### The weekly upgrade

The unattended upgrade runs on Saturday, so that a slow run costs one morning a week and Sunday's
reboot restarts what it upgraded. A security update waits up to six days. The drop-in
`units/apt-daily-upgrade-dropin.conf` sets these limits:

| Setting | Why |
|---|---|
| `MemoryHigh=160M` | The kernel reclaims the run's own pages before other services' pages. |
| `IOReadIOPSMax=` 150 on `/dev/mmcblk0` | Caps swap-ins, which are 4 KiB random reads. The card peaks near 450. |
| `IOReadBandwidthMax=` 4M | Caps reads below the card's peak of 10 MB/s. |
| `CPUWeight=20` | A fifth of a default service's share when the CPU is busy. |

- **No write cap.** `dpkg` calls `fsync()` after each file, and an ext4 journal commit waits on a
  throttled group's data. A write cap would stall every other writer.
- **No `IOWeight=` or IO scheduling class.** The card's `mq-deadline` scheduler ignores them.
- **To remove the memory ceiling**, set `MemoryHigh=infinity` in that drop-in.
- The caps make a heavy run longer, and it holds the apt lock for longer. The updater's
  `homelab-reconcile --wait-for-apt` waits behind that lock.
- The drop-in runs `systemctl reload log2ram.service` first, so a reset during the run keeps the
  day's logs up to that point.

The Pi also sets `Unattended-Upgrade::MinimalSteps "false"`, so the run installs in one `dpkg` step.
With the default, unattended-upgrades re-solves the apt cache before each small step, and each solve
swaps back in from the card. daniel-box and daniel-server keep the default.

- An interrupted run can leave more packages half-configured. `sudo dpkg --configure -a` on daniel-pi0
  repairs them.
- To check the setting, run `apt-config dump | grep MinimalSteps`. To judge it, read the step gaps in
  `/var/log/unattended-upgrades/unattended-upgrades-dpkg.log` after a Saturday run. No gap should
  pass 10 minutes.

### Kernel upgrades on Sunday

**The unattended upgrade never installs or removes a kernel on daniel-pi0.** One takes 20 to 35
minutes and saturates the SD card. In two measured runs, full IO pressure read 69%, load reached 18
and up to 19 tasks were blocked. A watchdog reset in the middle of one can leave the Pi unable to
boot.

- `/etc/apt/apt.conf.d/53homelab-pi-kernel-window` blacklists the kernel packages and turns off
  kernel removal. `linux-firmware`, `linux-libc-dev` and `linux-tools-common` stay in the Saturday
  run.
- `homelab-kernel-upgrade.timer` runs `apt-get install --only-upgrade linux-raspi` on Sunday at
  06:00 UTC, `pi_kernel_upgrade_lead_minutes` (90) before the weekly reboot. The reboot waits for an
  install that runs late, then boots the new kernel. An install that ends more than 15 minutes
  after the reboot's slot opens misses it, and the kernel boots a week later.
- `homelab-apt-autoremove` removes the unused kernels on Sunday at 02:00.

Alertmanager mutes every daniel-pi0 alert from 06:00 until the `weekly-reboot` mute opens at 07:25. A
fault that lasts still pages when that mute closes at 08:15. To install a kernel by hand, run
`sudo systemctl start homelab-kernel-upgrade` on the Pi from a LAN session, then reboot. To pause the
timer, run `sudo systemctl mask --now homelab-kernel-upgrade.timer`. To resume it, `unmask` it and
then `start` it.

### The apt cache and `needrestart`

- **`apt-get` deletes each package file after it installs it**
  (`APT::Keep-Downloaded-Packages "false"`), and `apt-get clean` runs after each Saturday
  upgrade. It removes what a failed install leaves. By default the cache grows by hundreds of megabytes on the SD card.
- **`needrestart` skips its kernel check** (`$nrconf{kernelhints} = 0`). That check reads every
  kernel image while holding the `dpkg` lock. Service restarts after a library upgrade stay on.
- **The `update-notifier` apt hooks are commented out** in `99update-notifier`, because each ran
  `apt-check`.

### Updater poll memory peak

`homelab-updater-poll` runs every minute (`updater_poll_interval`) and starts
`homelab-updater.service` only when the homelab repository publishes a newer package. The poll exists
because an updater run with nothing to install peaked at 114 MB, on a board with about 167 MB free.
An install costs more than the poll, and two publishes a few minutes apart can each start one.

The limit for the poll is 23.8 MB, a quarter of the memory of an `apt-get` download. On 2026-11-03 it
peaked at 11.4 MiB as root, and at 6.3 to 17.0 MiB in three unprivileged runs. The margin is modest,
so re-measure after a change to the script:

```bash
sudo systemd-run --wait --pty -p MemoryAccounting=yes sh -c '/usr/lib/homelab/homelab-updater-poll; cat /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/memory.peak'
```

Read the number the command prints, not systemd's summary line, which under-reports by two orders of
magnitude. If a root peak reaches 23.8 MB, lengthen the poll's `OnUnitActiveSec=` first. The daily
updater timer bounds the wait whatever the interval. The path that starts the updater is unmeasured.

## Health checks and logs

`sd-card-health` runs every 5 minutes on daniel-pi0 and daniel-pi5. It reads the root filesystem's
ext4 `errors_count`. SD cards have no SMART, so a count above 0 is the card's only health signal: read
`dmesg`, run `fsck` and replace the card. `CheckFailed` reports a `down`, and `CheckNotReporting` a
verdict that stops arriving.

### Log shipping

`homelab-log-forwarder.service`, a second `rsyslogd`, pushes three sources to `loki-homelab`:

- `/var/log/pi-health/*.log`, the log files of the host packages' own jobs.
- The journal's lines at warning or worse. To read them, query
  `{machine="daniel-pi0", filename="/var/log/pi-health/journal.log"}`. The label names no file.
- Each ssh sign-in in `/var/log/audit/audit.log`, and nothing else from it. To read them, query
  `{job="audit", machine="daniel-pi0"}`: each line has the account and the address, and no key
  fingerprint.

It also sends a line of its own every 30 minutes, and `LokiPiLogsSilent` fires when no line arrives in
3 hours.

- **The journal's cursor is on the card.** The first run after a hard reset sends what the last boot had
  not sent.
- **Lost read access fails the unit.** `rsyslogd` otherwise runs on without the journal. The
  `ExecStartPre=` check uses `head -c0`. Do not swap in `test -r`: the Pi's `test` ignores the
  journal's ACL.
- **A kernel line reads `kernel: <message>`, with the space.** `HostOutOfMemoryKill` searches for it, and
  rsyslog's journal reader strips it, so the forwarder's template adds it back.

## Host metrics

`node_exporter.service` runs as the `node_exporter` user on the Pi's LAN address, port 9100. `ufw`
admits daniel-box, with its WiFi standby address while one is set, and daniel-server
(`hosts/lib/tests/host_baselines/test_pi_firewall_and_maintenance.py::test_the_node_exporter_port_admits_only_its_two_callers`).
Prometheus scrapes from daniel-box. The etcd restore drill on daniel-server dials the port to prove
that its test VM cannot. `homelab-tools` ships the binary. One
Renovate group moves its version and the cluster DaemonSet's together.

- The `netclass` collector is on, so a link flap on the USB Ethernet adapter shows as
  `node_network_carrier_changes_total`.
- The textfile directory is `/var/lib/node-exporter-textfile` (root, group `sys_user`, mode 2775). The
  component is its only creator on the Pi, and the updater fails without it.

## Resolver and hostname

`/etc/resolv.conf` is a static file that lists the cluster Pi-hole first and a public resolver behind
it. systemd-resolved is disabled. daniel-box renders the same template.

**The order is the whole failover.** The client tries Pi-hole first on every query, because `rotate`
stays unset. While Pi-hole is down, each lookup waits 2 s and then asks the public resolver. It goes
back on the next query. Nothing on the Pi caches DNS. To verify, send a marked query: the Pi must
show in Pi-hole's client list by its LAN address, not a `10.42.x` one.

`/etc/hosts` carries `127.0.1.1 <hostname>`. Without it, every `sudo` waits on the resolver, which is
slowest during the outage that brings an operator here.

## One-time setup on a rebuild

Step 4 of `hosts/bootstrap-host.sh` does this once, and it persists on a running Pi:

- **Purged:** Open vSwitch, snapd, fwupd and `appstream`. Open vSwitch pinned about 14 MB with no
  bridges. fwupd's hourly refresh swap-thrashed the board, and firmware arrives through apt. One
  `appstream` refresh ran for 53 minutes on 2026-11-05.
- **Masked:** `rsyslog.service`, because journald is the log of record, and `wpa_supplicant.service`,
  because the Pi is wired. A mask survives a package update. `has_rsyslog: false` in
  `hosts/daniel-pi0/vars.yml` keeps the `rsyslog-filter` component off the Pi. Flip it if you unmask
  rsyslog.
- **Removed:** rsyslog's text logs.

To purge `appstream` by hand on a Pi that is already up:

```zsh
ssh -t daniel-pi0 'sudo apt-get purge -y -o DPkg::Lock::Timeout=600 appstream'
```

## Why it works this way

- **2026-08-29.** earlyoom's swap threshold had never let it act, so memory alone decides.
- **2026-09-27.** `--sparse` had corrupted 37 rotated logs under `/var/hdd.log`. The content was
  intact, and a sweep of `/var/log` alone read green.
- **2026-10-11.** The journal copy outgrew `SIZE`, and Log2Ram refused to start. The journal got a
  file-count cap.
- **2026-11-13.** `needrestart` restarted the watchdog daemon during an unattended upgrade. The start
  was cancelled, and the daemon stayed down for 9.5 hours. The drop-in followed.
- **2026-11-22.** Four hours of swap thrash and a reboot left no journal line, so the warnings are
  copied to a file.
- **2026-11-26.** Three resets during upgrades lost the night's logs, so Log2Ram syncs before each
  upgrade and kernels moved to Sunday.
- **2026-12-03.** The load test rebooted the Pi while `dpkg` was still writing, so it is off.
- **2026-12-10.** An upgrade ran for over 8 hours in a swap thrash, so it got a memory ceiling.
- **2026-12-17.** A run took 7 h 18 min for ten packages, 6 h 45 min of it between steps. The upgrade
  became weekly, with read caps and `MinimalSteps` off. The operator declined a time limit, which
  would leave `dpkg` half-configured, and a kill on memory pressure.
