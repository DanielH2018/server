# Pi host tuning record

What each step of the Pi's tuning does on daniel-pi, and the measurements behind the numbers it
sets. Since H7.25 the `optimize_pi` role is empty and `homelab-daniel-pi` ships the steps:
`hosts/components/pi-tuning/` (zram, Log2Ram, the watchdog, earlyoom, the log caps, the apt
timers), `pi-node-exporter/`, `pi-resolver/` and `pi-peer-backup-target/`. Each `component.yml`
header carries the rules a session must not break; this page is the working-out, read when you
edit one of them. The task and tag names below name the Ansible-era steps, which the git history
keeps (`git show 4e5d0b8f9:ansible/roles/setup/optimize_pi/tasks/main.yml`). The three
heartbeats below left the role in H3.8b. The `homelab-daniel-pi` package ships them
from `hosts/components/pi-heartbeats/`, whose `CLAUDE.md` carries the recovery
heartbeat's Autonomous-role contract.

The board is a Raspberry Pi Zero 2 W with 512 MB of RAM, so nearly every number here was
picked against a memory ceiling rather than a CPU one.

## Granular tag rules, before H7.25

Until H7.25 the role's tags let one section run without the whole role, and three cases made a
task carry a tag it did not obviously belong to:

- The shared prep tasks are dual-tagged: `Set variables` is `[gpu-mem, zram]`, and the
  config.txt path detection is `[gpu-mem, watchdog]`, so a scoped run still gets the facts it
  consumes.
- `log2ram` also covers the log RAM-budget tasks — the journald cap, acct retention, the auditd
  cap and its rotation cleanup, sysstat retention. They exist only because of the tmpfs.
- `sd-health` and `recovery-health` each create `/etc/homelab/interim/`, so either tag alone
  stages its heartbeat's push-token file into a directory that exists.

## Boot config, GPU split and zram

The role picks `/boot/firmware/config.txt` (Bookworm) over `/boot/config.txt` (Bullseye)
before it writes either, and sets `gpu_mem=16` to reclaim RAM on a headless host.

zram comes from `zram-tools` with `PERCENT=100` and `ALGO=zstd`. 100% is uncompressed
*capacity* of about 456 MB, raised from 75% on 2026-09-18 when the device was 77% full and
31 MB had spilled to the SD swapfile; the task comment has the numbers.

**Do not shrink `PERCENT` to reclaim RAM** — the arithmetic runs the other way. Measured
2026-08-29 from `/sys/block/zram0/mm_stat`: 275.7 MiB stored in 62.4 MiB of physical RAM, a
**4.61:1** ratio, better than the ~3.5:1 the role first assumed, with `mem_used_max` at
76.6 MiB as the historical worst case. zram is the cheapest RAM on the box, and pages it
cannot hold go to the SD-card swapfile at roughly 1000× the latency.

Two zram-aware VM sysctls go with it. `vm.swappiness=130` says zram swap is cheaper than
evicting hot page cache — daniel-server runs 10 for the opposite reason. `vm.page-cluster=0`
turns off readahead on a random-access device, worth about 8× lower swap-in latency.

A third sysctl, `vm.min_free_kbytes=8192`, keeps a larger reserve for atomic allocations. The
USB Ethernet adapter's receive path (`rx_submit -> __alloc_skb`) failed four order-3
`GFP_ATOMIC` allocations in 24 hours on 2026-11-22/23 (#10037), and each failure drops that
receive URB's packets. The kernel's auto-sized reserve was 2480 KiB. 8192 KiB is about 1.8% of
the Pi's 452 MiB of RAM. A reserve of 32 or 64 MiB would push the working set into swap on a box
that has swap-thrashed before. If the failures persist, the next step is 16384 or a smaller
receive buffer on the adapter, not a larger reserve.

## Log2Ram, and why `--sparse` is patched out

`homelab-daniel-pi` depends on Ubuntu's `log2ram` package, so step 5 of `hosts/bootstrap-host.sh`
installs it with the host package to spare the SD card from log writes. A rebuilt Pi moves
`/var/log` to RAM at its first reboot after that step.
**The package runs a copy with `--sparse` patched out of both of Log2Ram's `rsync` command lines**, because
`--sparse` with `--inplace` corrupts any file whose content ends in NUL bytes. rsync seeks
over the source's NUL run rather than writing it, and `--inplace` writes into the live
destination, so the previous file's bytes survive at those offsets. That clobbered the
trailing NULs of the gzip ISIZE field in 6 of 9 rotated `/var/log/apt/history.log.*.gz` on
daniel-pi, which `gzip -t` reports as "invalid compressed data--length error" (#2694).

**The log content was never lost.** The CRC32 matched in every case, so `zcat` recovers every
byte, and only `gzip -t` and `zgrep`'s exit status disagree. Which files survive is a coin
flip on what the previous file left at those offsets, so a clean `gzip -t` proves nothing
about the sync.

**Do not "simplify" this to `USE_RSYNC=false`.** That conf knob takes Log2Ram's
`cp -rfup --sparse=always` fallback, which is byte-correct but has no `--delete`: files
deleted from the tmpfs would linger on the SD card, and `sync_from_disk` would restore them
into the RAM-backed `/var/log` at boot. The task carries a `# DECIDED:` marker with the byte
evidence and the rsync version it was reproduced under.

**The patch is forward-only.** Repairing the six already-corrupt files needs a privileged
write on the Pi; they are readable as they stand and age out as they rotate.

**The patch makes the SD copy of the journal dense.** journald's archives in the tmpfs are
mostly holes: an archive holding a few hundred KB of entries is 8 MiB long. Without
`--sparse`, rsync writes each hole to the card as real zeros. journald measures
`SystemMaxUse=32M` in allocated blocks in the tmpfs, so it never vacuumed those archives. On
2026-10-12 it reported 32.5M for files with 48 MiB of apparent size. log2ram's daily write runs
`journalctl --rotate` and adds two archives a day. Between 2026-10-05 and 2026-10-09 the synced
tree grew from 71 MB to 143 MB. log2ram's start-up guard runs `du` on the SD copy and refuses to
mount the tmpfs when the copy exceeds `SIZE`. That is how the 2026-10-11 boot left `/var/log`
on the card (#4583). The guard's own error message is lost, because log2ram runs before journald
starts. The empty `/var/hdd.log` and a start that exited after 1.1s with status 1 identify the
guard. `systemctl status` dated the failure 2026-07-28, which is the Pi's clock before NTP sync,
not the real date. The fix is a file-count cap in the journald drop-in, described below.

**Recovering from a refused start takes a reboot.** Installing the journald cap restarts
journald, which trims the journal on the card, but nothing starts the failed `log2ram.service`.
log2ram mounts its tmpfs only at boot, and reconcile marks the host reboot-pending only when
`/etc/log2ram.conf` changes. Reboot the Pi by hand after the install. Then check that `systemctl is-active log2ram` prints `active` and that
`findmnt /var/log` shows a tmpfs.

**An unclean reset could trip the guard again until #8234.** On 2026-11-12 the watchdog reset
the Pi at 12:43 UTC during an AIDE scan (#8084). log2ram exited with status 1 at the next boot,
and `PiSdHealthFailed` paged for two hours. The card was healthy: every pi-sd-health line in
that window reads `errors_count=0`. It failed on the other two legs, because `/var/log` was not a
tmpfs and `/var/hdd.log` held no rotated `.gz`. The start path has two `exit 1` lines. One is
`is_safe`, which cannot fire right after the script's own `mkdir`, so the size guard refused the
start. The second AIDE reset, at 14:46, booted cleanly. While `/var/log` sat on the card,
journald could see the real size of its archives and vacuumed them to `SystemMaxUse`.

The journal cap had assumed the other half of `SIZE` held everything else. On 2026-11-14 the
SD copy was 99 MB: 45 MB of journal and 37 MB of pacct, mostly the uncompressed 22 MB
`pacct.0`. With 2 MiB archives the worst case was about 154 MB, and 1 MiB archives brought
it to about 120 MB. Rotating pacct at `size 10M` (below) and keeping 40 journal archives
bring it to about 93 MB, which leaves about 35 MB of headroom. That sum includes about
8 MB that no cap bounds. On 2026-12-03 that share was mostly cloud-init's and
`dist-upgrade`'s logs from the 26.04 upgrade, `pi-health`, the rotated `dpkg.log` and
`wtmp`. From 2026-11-29 to 2026-12-03, Prometheus recorded at most 85 MB of `/var/log`
use on daniel-pi, above the 80 MB that #10140's verify-by asks for.
`test_the_whole_sd_copy_fits_under_the_log2ram_boot_guard` in
`hosts/lib/tests/host_baselines/test_pi_log_tmpfs.py` sums the journal, pacct, auditd and
sysstat caps and the measured rest of the tree against `SIZE`.

**A smaller archive size needs a one-time vacuum by hand.** journald never resizes an archive
it has written. It deletes the oldest only once `SystemMaxFiles` newer ones exist, so the
2 MiB archives would stay for about 8 days at 4 a day. Until the count fills, the new 1 MiB
archives add to them: 24 old archives plus 8 new ones is about 60 MB of journal. That brings
the SD copy back near `SIZE`, and an unclean reset in that window can repeat the refusal.
To clear the old archives, run these on the Pi once the package carrying the drop-in has
installed. They need root, so they are operator-only:

```bash
sudo journalctl --vacuum-files=8
sudo systemctl reload log2ram
```

The first keeps the 8 newest archives, about 2 days. The second runs log2ram's write, which
rotates the journal and syncs the deletions to the card. Then check that
`du -sh /var/hdd.log/journal` reads under 34 MB.

## Watchdog and debloat

The hardware watchdog is `dtparam=watchdog=on` plus the `watchdog` daemon, which feeds the
device. A hung kernel or a dead daemon stops the feed, and the board resets. The daemon runs no
load test: `max-load-1`, `max-load-5` and `max-load-15` are all 0.

**The load test is off because load on this board measures the SD card, not a hang.** The
operator ruled on 2026-12-03 (#10338). Load counts tasks blocked on I/O, and the card shows
about 11% full I/O pressure while idle. Each unattended upgrade drove load past every limit
tried, while `dpkg` was still writing files. On 2026-12-03 `apt-daily-upgrade` started at 05:27,
`dpkg` last wrote a package list at 05:51, and `node_load1` read 24.06 at 06:05 and 26.1 at 06:07.
The Pi booted at 06:08. On 2026-11-26 and 11-27 load passed 20, then the Pi answered no scrape
for 12 to 14 minutes and reset. Mornings without a reset peaked at 18.7 or below. earlyoom ends
a memory spiral, and the upgrade's memory ceiling bounds a slow swap thrash, both below.

All three limits are declared at 0, because the daemon derives an unset one from `max-load-1`,
and the line arm never removes a line it wrote. The history of the load test follows.

`watchdog.conf(5)` gives the derived defaults: three quarters of `max-load-1` for `max-load-5`
and half for `max-load-15`. Until 2026-11-25 only `max-load-1 = 24` was set, so the daemon also
rebooted the Pi at a 5-minute load of 18 or a 15-minute load of 12 (#10087). The
daemon's log format prints the loads as integers, and the reboots below fit a trip at 13 rather
than 12. Prometheus holds the 15-minute load before each
unscheduled reboot from 2026-11-09 to 2026-11-25 that happened while the daemon ran:

| Reboot (UTC) | Last `node_load15` before it | Highest `node_load1` before it | Work in progress |
|---|---|---|---|
| 2026-11-09 04:03 | 13.35 | 20.51 | not established |
| 2026-11-12 12:43 | 12.73, two minutes earlier and rising | not read | AIDE scan (#8084) |
| 2026-11-12 14:46 | 13.07 | not read | AIDE scan (#8084) |
| 2026-11-24 06:02 | 12.70, three minutes earlier and rising | 18.4 | kernel 7.0.0-1024 install |
| 2026-11-25 05:53 | 8.8 at 05:44, then no scrape | 15.4 | kernel 6.8.0-1068 removal |

Two higher peaks did not reboot the Pi: 17.2 on 2026-11-05 and 15.6 on 2026-11-06. The daemon was
stopped during the second, and `pi-watchdog-health` did not report during the first. One reading
of 13.02 on 2026-11-10 is the exception: the daemon ran and the Pi stayed up.

On 2026-11-25 the file times on the card show the sequence. `apt-daily-upgrade` started at
05:27:21, the kernel removal ran from 05:29 to 05:39, and `/var/mail/root` was last written at
05:53:32. The daemon mails root before it reboots the board (`admin` in `watchdog.conf(5)`).
Only root can read that mail, and nobody has read it. To read it on the Pi, run
`sudo tail -20 /var/mail/root`.

A watchdog reboot in the middle of a kernel install can leave the Pi unable to boot. On
2026-11-24 the install wrote the initial RAM disk image at 05:45 and the boot firmware at
05:46-05:47, 15 minutes before the reboot. The Pi was still writing files at 05:49 on 2026-11-24
and at 05:53 on 2026-11-25, so a hang is unlikely. Kernel installs and removals no longer run
in the weekday unattended upgrade, as the section on the Sunday kernel window below describes.

A stopped daemon looks healthy from outside, because `wd_keepalive` is meant to take over the
device. systemd can fail to start it: on 2026-12-03 a restart logged `Failed to enqueue
OnFailure=wd_keepalive.service job`. `homelab-pi-watchdog-health.timer` reads the unit's state every 5
minutes, and `PiWatchdogFailed` fires once it has stayed down for 30 minutes. That wait outlasts
the stop an `initial_setup` apply holds on purpose, which took 7m53s on 2026-11-01. The heartbeat
only reports. To clear the alert, run `sudo systemctl start watchdog` on the Pi.

**A restart of the daemon needs the `pi-tuning` drop-in to finish.** The packaged
`watchdog.service` ends every stop as a failure on purpose, so that
`OnFailure=wd_keepalive.service` keeps the hardware watchdog fed. `wd_keepalive.service` conflicts
with `watchdog.service`, so systemd cancels the start half of a `systemctl restart`. On 2026-11-13
an unattended upgrade of libc6 ran `needrestart`, which restarted thirteen services at 05:33 UTC.
Its log reads `Job for watchdog.service canceled.`, and the daemon stayed down for 9.5 hours,
until the operator started it. The watchdog package's `postinst` script restarts the daemon the
same way.
`units/watchdog-dropin.conf` sets `OnFailureJobMode=fail`, which refuses the `wd_keepalive` start
while a job for `watchdog.service` is queued. A stop and a daemon that died queue none, so both
still start `wd_keepalive`. Stand-in units under systemd 255.4, the Pi's version, gave these
results:

| Event | Packaged units | With the drop-in |
|---|---|---|
| `systemctl restart` | `wd_keepalive` runs, the daemon is down | the daemon runs |
| `systemctl stop` | `wd_keepalive` runs | `wd_keepalive` runs |
| the daemon is killed | `wd_keepalive` runs | `wd_keepalive` runs |

`test_a_restart_leaves_the_watchdog_daemon_running_and_a_stop_or_a_crash_starts_the_keepalive`
in `hosts/lib/tests/components/test_pi_watchdog_dropin.py` repeats the table on any host with a systemd
user manager.

The debloat step purges Open vSwitch, which was installed with no bridges and no netplan
config yet mlockall-pinned about 14 MB, and snapd, which had zero snaps. Both are
dependency-safe: netplan only Suggests OVS. It also purges fwupd — its hourly
`fwupd-refresh.timer` swap-thrashed the 512 MB board into healthcheck-timeout storms and
autoheal restart loops while never surviving its own 25 s dbus activation timeout, and Pi
firmware arrives through apt rather than LVFS.

The debloat step also purges `appstream`. Its conffile `/etc/apt/apt.conf.d/50appstream` makes
every successful `apt-get update` run `appstreamcli refresh --source=os`, which refreshes a
catalogue for graphical software centres that nothing on the Pi reads. On 2026-11-05 one refresh
ran for 3193 s in state D, at load 15.9, with 8 MB free and about 5000 KB/s of swap traffic each
way. Other apt users queued behind it, and `dockerd` stopped answering `docker ps`.

The hook fires on every path into apt, so the 04:20 and 05:20 UTC apt timers do not bound it:

- `homelab-updater` fetches its own source with a scoped `apt-get update`. The hook ignores that
  scope and refreshes the whole catalogue. `homelab-updater-poll.timer` starts the updater once
  per published version of a package the Pi installs, so a publish can start a refresh at any
  hour. The process
  table read on 2026-11-05 at 01:35 UTC showed `appstreamcli` in `homelab-updater.service`'s
  cgroup, under the updater's `apt-get update`.
- **HISTORY —** `initial_setup`'s *Update and upgrade system packages* task ran the hook through
  the Ansible apt module, until H7.55b deleted the role.

The purge is dependency-safe. `apt-get -s purge appstream` on the Pi removes that one package,
because `packagekit` only Recommends it and needs `libappstream5`, which stays. `apt-get
dist-upgrade` installs a Recommends only when a package newly adds it, and `homelab-updater`
installs with `--no-install-recommends`, so neither path brings `appstream` back. The purge covers
the Pi alone, because daniel-box and daniel-server have the memory to run the hook.

The bootstrap step runs only on a rebuild, so a Pi that is already up takes this purge by hand:

```zsh
ssh -t ubuntu@10.0.0.139 'sudo apt-get purge -y -o DPkg::Lock::Timeout=600 appstream'
```

Three things are masked rather than purged, so a package update cannot silently re-enable
them:

- **rsyslog**, whose text logs were a second copy of the journal written into the RAM-backed
  `/var/log`. journald is the log of record here. The mask is
  why `hosts/daniel-pi/vars.yml` sets `has_rsyslog: false`: a host with that flag never lists
  the `rsyslog-filter` component, because its rsyslog restart fails on a masked unit (#1946).
  Unmasking rsyslog means flipping that flag too.
- **wpa_supplicant**, because the Pi is on wired ethernet with `wlan0` DOWN.
- The stale `aideinit` log at `/var/log/aide/aide.log`, about 9 MB of dead RAM — the weekly
  `aide --check` logs to journald.

Together these reclaimed about 17 MB on 2026-07-06.

## The log RAM budget

`/var/log` is log2ram's RAM-backed tmpfs, and the `pi-tuning` component declares its size rather
than inheriting it, with `LOG_DISK_SIZE`, `ZL2R` and `COMP_ALG` beside it:

--8<-- "assets/generated/fragments/pi-log2ram.md"

log2ram 1.7.2 ships exactly those four values and daniel-pi's `/etc/log2ram.conf` is
byte-identical to upstream's, so the declaration writes nothing today. It costs something only
when a package default moves, which is when the caps below need the number pinned — log2ram
shipped `SIZE=40M` before 128M. #2714 read the live file as hand-edited; it is not, and its
duplicate `JOURNALD_AWARE=true` is upstream's own bug at 1.7.2, fixed on master.

**The duplicate line stays.** Both copies read `true`, log2ram sources the file, so the last
assignment wins and the duplicate is inert — while deleting a shipped line would make the
conffile dpkg-MODIFIED and manufacture the apt-upgrade conffile prompt #2714 wanted gone. Until
H7.25 a task also counted the DISTINCT `JOURNALD_AWARE=` values and failed on anything but one
(#2726), so two lines that disagree — where the effective value is silently whichever sits last
— stopped the play. The line arm edits only the four keys above and never touches
`JOURNALD_AWARE`, so that read went with the role.

The caps themselves, set when the tmpfs was 81% full on 2026-06-11:

- A Pi journald drop-in, `60-homelab-pi.conf` with `SystemMaxUse=40M`, overrides
  initial_setup's server-sized 1G cap. Its `SystemMaxFiles=40` and `SystemMaxFileSize=1M`
  bound the journal's SD copy at 40 MiB plus the two active files, because `SystemMaxUse`
  cannot see the zeros written to the card (#4583, #8234, above). The files are small rather
  than few, because every rotation writes a full-size archive whatever it holds. The Pi made
  about 4 archives a day on 2026-11-12 and 11-13: log2ram's daily rotate archives the system
  and user journals, and each journald restart and boot adds more. An archive held about
  270 KB, so 1 MiB holds one. The sync before each unattended upgrade, described below,
  adds a fifth archive a day, so 40 archives keep about eight days of history. That covers
  the weekly rkhunter report, which logs to the journal.
- `rotate 3` in `/etc/logrotate.d/acct` cuts pacct retention from 30 generations to 3:
  `pacct.0`, `pacct.1.gz` and `pacct.2.gz`. The stanza's `start 0` and `delaycompress`
  leave `pacct.0` uncompressed. Ubuntu 26.04's acct 6.6.4 rotates pacct only through that
  logrotate stanza. A scratch logrotate run on daniel-pi on 2026-11-26 confirmed the
  generation count `rotate 3` keeps.
  **HISTORY —** On 24.04, savelog in `/etc/cron.daily/acct` rotated pacct and read
  `ACCT_LOGGING="3"` from `/etc/default/acct`. 26.04's acct ships no cron script and reads
  nothing from that file, so the line left there does nothing.
- `size 10M` replaces the stanza's `daily`, and a drop-in runs `logrotate.timer` hourly.
  pacct grows about 28 MB/day from healthcheck exec churn, so it rotates about every nine
  hours, and the three generations cover about a day and a half. Each file stops at about
  11 MB, the cap plus an hour's growth. The two gzipped generations hold about 2 MB each,
  so pacct holds about 27 MB at its peak.
  A `daily` stanza decides by the date in `/var/lib/logrotate/status`, which is on the
  card. A reset before log2ram's 23:55 sync restores the tmpfs from the card and loses the
  night's rotation, while the state file keeps recording it as done (#10233). pacct then
  went without a rotation from 2026-11-23 and filled `/var/log` to 88% by 2026-11-26. A
  `size` check reads only the file, so the first hourly run after the reset rotates it.
  Every other `daily` stanza still rotates once a day, by its date in the state file.
- A drop-in for `apt-daily-upgrade.service` runs log2ram's write before every unattended
  upgrade run. The Pi reset near 06:00 on 2026-11-24, 11-25 and 11-26, each time during
  or just after that run (#10141). Each reset restored the tmpfs from the 23:55 sync, so
  it lost the night's logs and the upgrade's own record in `/var/log/apt` and
  `/var/log/unattended-upgrades`. With the drop-in, a reset loses only what the run wrote
  since it started.
- auditd is capped to a 12 MB ceiling. Its free-space thresholds have their own section below.
- `HISTORY=2` cuts sysstat's shipped 7 days — 18 sa/sar files, 9.9 MB — to 2.

**Every cap here is a cap, never a disable.** `sar`, `lastcomm` and `ausearch` each have a
triage row in `docs/hosts/security-tools.md`, so a census that finds no machine consumer has not
found that nothing reads them.

**These trims pay twice.** `Shmem` is about 2.6 MB against 75 MB of content in the tmpfs, so
most of `/var/log` is itself swapped into zram. Freeing a megabyte here frees both the
compressed physical page *and* a megabyte of zram capacity — and capacity is the axis under
pressure, since zram runs about 81% full with the SD-card swapfile already carrying overflow.

## auditd's free-space thresholds, and the log that was silent 74% of the time

auditd suspends logging when a write finds less free space than `admin_space_left`, and only a
restart resumes it. The unit stays active the whole time. The packaged thresholds are sized for a
disk: `space_left = 75` and `admin_space_left = 50`, in MB, with
`admin_space_left_action = SUSPEND`. `/var/log` is the 128 MB tmpfs, and the caps above leave it
less free space than that by design.

Measured on 2026-11-13:

- In the 7 days before, the tmpfs never had more than 72.7 MB free, and it had less than 50 MB
  free for 42% of the time. The 30-day low was 13 MB.
- Process accounting is the largest tenant at 33 MB. `pacct.0` stays uncompressed for a day, at
  22 MB. The journal held 30 MB and the audit logs 9 MB.
- The three audit log files held four stretches of records between 2026-11-01 21:15 and
  2026-11-12 14:45 UTC, each starting at a boot. They add up to 74.9 hours of the 283.6 hours to
  the time of the measurement.
- Two of the three stops that were not a reboot fell within a minute of the tmpfs dropping under
  50 MB free. The third, on 2026-11-08 at 23:55, had 63 MB free and is unexplained.
- After the reboot on 2026-11-12 at 14:46 the tmpfs had 36 MB free. auditd logged "Audit daemon is
  suspending logging due to low disk space" at start and wrote nothing for 26 hours.

No check reported any of it, because every check read the unit's state.

The `pi-tuning` component sets `space_left = 10` and `admin_space_left = 5`, both under the 30-day
low. It sets `admin_space_left_action = ROTATE`, so a write below 5 MB free drops the oldest 4 MB
log file and logging goes on. auditd refuses to start unless `admin_space_left` is the smaller
number. `disk_full_action` and `disk_error_action` stay `SUSPEND`, so a full tmpfs still stops
the log.

`homelab-pi-audit-health.timer` covers what is left. Every 5 minutes it reads the unit's state and
the time of the last write to `audit.log`, and it reports `down` when the unit is active and the
log has had no write for 60 minutes. The Pi writes 400 to 1,250 audit records an hour and auditd
flushes every 50, so an hour with no write is not a quiet hour. `PiAuditFailed` fires once the
verdict has read `down` for 30 minutes. That wait outlasts a boot: log2ram restores the log with
its old modification time, and the Pi has no clock until NTP answers. To clear the alert, read
`df -m /var/log` on the Pi, then run `sudo systemctl restart auditd`.

## earlyoom, and the guard that was inert for its whole life

earlyoom kills the largest process when available memory drops under 10%, with `--avoid`
shielding systemd, sshd, dbus-daemon, dockerd, containerd and the watchdog. Before it, the
only escape from a memory spiral was the hardware watchdog hard-rebooting at load 24 after at
least ten minutes of stall.

**The swap threshold is deliberately non-binding (`-s 100,100`), and that reverses an earlier
setting.** It read `-s 10`, on the theory that a true spiral meant memory AND swap both
exhausted.
earlyoom's own help states the rule — "both memory and swap must be below minimum for earlyoom
to act" — and with 1.37 GB of combined swap (456 MB of zram, 350 MB when this was measured, at
priority 100, plus a 1 GB SD-card swapfile at -2) the swap half was unreachable. Measured
2026-08-29 across four hours of earlyoom's own report lines: memory available never left
30-34%, free swap never left 77-79%. **The guard was inert for its entire life**, which is why
the 2026-08-29 autoheal create-failure hit a box with no escape hatch at all.

`dbus-daemon` is in `--avoid` because Docker's cgroup driver is `systemd`: runc asks systemd
over dbus for a scope on every container start, so killing it leaves nothing able to start a
container.

**A slow swap thrash trips neither earlyoom nor the watchdog, so the unattended upgrade carries
a memory ceiling.** On 2026-12-10 the 05:28 UTC run was still going at 13:39, and the operator
rebooted the Pi. It had been swapping in about 550 pages a second, and full memory pressure
read 55%. Available memory stayed near 33%, far above earlyoom's 10%, and the load test has
been off since #10338. The runs before it lasted 52 minutes on 2026-12-08 and 3.5 hours on
2026-12-09.

The cause is the board's baseline. zram is 100% of RAM, and it held 376 MB 25 minutes after
boot, so an upgrade's extra memory spills to the swapfile on the card. Then sshd, alloy and
dockerd page from the card too, and the Pi's scrapes, logs and ssh fail together. The
`apt-daily-upgrade.service` drop-in sets `MemoryHigh=160M`
(`hosts/components/pi-tuning/units/apt-daily-upgrade-dropin.conf`). The kernel then reclaims
the run's own heap and the page cache `dpkg` fills before other services' pages, and a heavy run gets
slower instead of stalling the host. The upgrade's Python process held about 100 MB on
2026-12-10, so 160M leaves it room. To remove the ceiling, set `MemoryHigh=infinity` in that
drop-in. #11731 records the options the operator declined: a `RuntimeMaxSec`, which would
leave `dpkg` half-configured each day, and a kill on memory pressure, which would pick alloy or
the upgrade itself.

**The unattended upgrade runs once a week, on Saturday, with its SD card reads and CPU share
capped** (operator ruling of 2026-12-17 on #11731). The ceiling did not end the long runs. The
2026-12-17 run took 7 h 18 min for ten small packages, and for 6 h 45 min of that it sat in
unattended-upgrades' own Python, swapping its working set back in from the card. Its RSS was
18.8 MB, so the 160M ceiling never bound, and it stays.

- The timer drop-in fires on Saturday at 05:20 UTC. A run that thrashes now costs one morning a
  week, and Sunday's 07:30 reboot restarts what it upgraded. A security update waits up to six
  days for the run, while the Sunday kernel window keeps its own schedule.
- `IOReadIOPSMax=` and `IOReadBandwidthMax=` on `/dev/mmcblk0` cap the run's reads at 150 IOPS
  and 4 MB/s. The card peaked near 450 read IOPS and 10 MB/s in the two weeks before, and
  swap-ins are 4 KiB random reads, so the IOPS cap is the one that binds. Kernel
  7.0.0-1024-raspi has `CONFIG_BLK_DEV_THROTTLING=y`, which is what `io.max` needs.
- The card's scheduler is `mq-deadline`, which ignores `IOWeight=`, `IOSchedulingClass=` and
  `IOSchedulingPriority=`. The drop-in sets none of them.
- The drop-in caps no writes. `dpkg` calls `fsync()` after each file, and an ext4 journal
  commit waits on a throttled cgroup's ordered data. A write cap would therefore stall every
  other writer's `fsync()` behind the run.
- `CPUWeight=20` gives the run a fifth of a default service's share when the CPU is contended.
- The caps make a heavy run longer, and the apt lock stays held for longer with it. The
  updater's `homelab-reconcile --wait-for-apt` waits behind that lock.

**The unattended upgrade runs as one `dpkg` step on daniel-pi** (operator ruling of
2026-12-17 on #12381). With `Unattended-Upgrade::MinimalSteps` at its default of true, unattended-upgrades
re-solves the apt cache before each small step. On the 2026-12-17 run, 6 h 45 min of the
7 h 18 min passed between steps with nothing installing, and on 2026-12-16 one gap lasted
57 minutes.

- `/etc/apt/apt.conf.d/53homelab-pi-minimal-steps`
  (`hosts/components/pi-tuning/templates/apt-minimal-steps.conf`) sets `MinimalSteps "false"`.
  It sorts after the shared `52unattended-upgrades-local`, which leaves the key unset, so
  daniel-box and daniel-server keep the default.
- An interrupted run can leave more packages half-configured than with `MinimalSteps` on, and
  `sudo dpkg --configure -a` on daniel-pi repairs them. The one solve may also hold more memory
  at once than each small solve did.
- To check it on the Pi, run `apt-config dump | grep MinimalSteps`. To judge it, read the step
  gaps in `/var/log/unattended-upgrades/unattended-upgrades-dpkg.log` after a Saturday run: no
  gap should pass 10 minutes.

## apt timers pinned to the quiet hour

A drop-in per timer (`hosts/components/pi-tuning/templates/apt-daily*-quiet-hour.conf`) pins
each timer to one time, ±10 min. `apt-daily` runs every day, and `apt-daily-upgrade` once a
week:

--8<-- "assets/generated/fragments/pi-apt-timers.md"

Ubuntu's default fires the
update half twice a day at any hour (`6,18:00` plus 12 h of randomness), and on this box each
firing is a four-minute 60 MB burst: measured 2026-09-18 at 15:05Z, memory PSI `full avg10`
45%, load 9.9, an RCU stall (#2007). The drop-in clears the packaged schedule with an empty
`OnCalendar=` first, and `hosts/lib/tests/host_baselines/test_pi_tuning_component.py` requires that line
and the window. The Pi memory budget review of 2026-09-18 has the host's numbers.

## Kernel packages install in the Sunday window

**The unattended upgrade never installs or removes a kernel on daniel-pi.** A kernel
install or removal saturates the SD card for 20 to 35 minutes. On 2026-11-24 (the 7.0.0-1024
install) and 2026-11-25 (the 6.8.0-1068 removal), I/O pressure `full` read 69% of the time,
load1 reached 18, and up to 19 tasks were blocked. Swap passed zram's 452 MB into the SD
swapfile in both windows. The operator chose the Sunday window on 2026-12-03 (#10141), and left
`vm.watermark_boost_factor` and the resource limits of `apt-daily-upgrade.service` alone.

Three pieces of the `pi-tuning` component carry it:

- `/etc/apt/apt.conf.d/53homelab-pi-kernel-window` adds the kernel packages to
  `Unattended-Upgrade::Package-Blacklist` and sets
  `Unattended-Upgrade::Remove-Unused-Kernel-Packages` to `false`. The patterns name
  `linux-raspi` and the versioned image, headers, modules, tools and ZFS-module packages.
  `linux-firmware`, `linux-libc-dev` and `linux-tools-common` stay in the daily run.
- `homelab-kernel-upgrade.timer` starts `homelab-kernel-upgrade.service`
  `pi_kernel_upgrade_lead_minutes` (90) before the cron of the weekly reboot, which is Sunday at 06:00
  UTC. The template `hosts/components/pi-tuning/units/homelab-kernel-upgrade.timer.j2` derives
  the slot from the reboot schedule. The service runs `apt-get install --only-upgrade linux-raspi`, and the 07:30 weekly
  reboot boots the new kernel. The service is ordered before `homelab-reboot.service`, so the
  reboot waits for an install that runs past 07:30.
- The Sunday 02:00 `homelab-apt-autoremove` removes the kernels the previous install left
  unused, so a removal also stays inside the Sunday window.

A Sunday install still loads the card, so Alertmanager mutes every daniel-pi alert from 06:00
until the `weekly-reboot` mute opens at 07:25. The timer and that `pi-kernel-upgrade` mute
both read `pi_kernel_upgrade_lead_minutes` in `estate/vars.yml`, so moving one moves the other.
A fault that outlasts the window still pages when the `weekly-reboot` mute closes at 08:15. To
install a kernel by hand, run `sudo systemctl start homelab-kernel-upgrade` on the Pi, then
reboot.

## node_exporter as a host unit

The `pi-node-exporter` component ships the unit, and `homelab-tools` ships the upstream v1.12.1
binary at `/usr/lib/homelab/bin/node-exporter`, checksum-pinned per architecture. A bump is a new
`homelab-tools` version, and reconcile restarts `node_exporter.service` when the unit changes.
Until H7.25 the `node-exporter-host` tag installed the tarball under `/opt`, with
`/usr/local/bin/node_exporter` a symlink to the pinned version. The unit runs as
the `node_exporter` system user on the LAN IP's port 9100 with the collector flags the
container ran, plus a UFW allow from `lan_subnet`. The unit turns the `netclass` collector back
on, with `--collector.netclass.ignored-devices` skipping `lo`, `docker0`, the Docker bridges and
the veth interfaces. A carrier flap on the USB Ethernet adapter then shows as
`node_network_carrier_changes_total` (#10006). H3.6 turned the textfile collector on over
`/var/lib/node-exporter-textfile`, where `homelab-updater` writes `homelab_host.prom`. A
`tmpfiles.d` line creates that directory with M3's owner contract: owner root, group `sys_user`,
mode 2775. The unit's `ExecStartPre=+` and `systemd-tmpfiles-setup.service` apply it. Nothing
else creates it on the Pi, and the updater fails without it.

It replaced the `node-exporter` container on 2026-09-18 (#2005; the retired role is at
`git show 2460d0675fd748e70fcbcde87185371ffd62402b:ansible/roles/containers/archive/node-exporter/`).
The trade was one containerd shim, about 5 MB, off a host that keeps 10-25 MB free — and this
was the one container whose host form changes no decision.
`hosts/tests/pi/test_pi_node_exporter_host_unit.py` holds the unit to the archived
compose's collector set with the `netclass` and textfile collectors on, the directory to the producer metric contract, and the
version to the cluster DaemonSet's.

**HISTORY — the node_exporter cutover.** It retired the container by hand (`docker rm -f node-exporter` and its `containers/node-exporter/` directory) before the first apply, because the container published the same IP and port the unit binds.

## SD-card health heartbeat, and the rotated-log sweep it carries

SD cards have no SMART, so `hosts/components/pi-heartbeats/templates/pi-sd-health.sh.j2` writes
the root filesystem's ext4 `errors_count` verdict to `pi-sd-health.prom` in node_exporter's
textfile directory. `homelab-pi-sd-health.timer` runs it every 5 minutes. A nonzero count is a
failing verdict, which `PiSdHealthFailed` pages, and a verdict older than 900 seconds trips
`PiSdHealthNotReporting`. The script pushed to a Kuma monitor until M6 batch B5's Cutover-2, and
B5's token PR retired its push token a week later.

**The same verdict carries the rotated-log integrity result** (#2715).
`pi-gz-integrity.sh.j2` (`homelab-pi-gz-integrity.timer`, daily 01:40 UTC, and a minute after
the timer starts so a fresh install has a verdict) runs `gzip -t` over every rotated
`.gz` under `/var/log` and `/var/hdd.log` and writes a two-line verdict to
`optimize_pi_gz_integrity_state_file`. The heartbeat reads that file and pushes `down` on a
failing verdict, on a verdict older than `optimize_pi_gz_integrity_max_age_h`, and on no
verdict at all.

**The heartbeat also checks that log2ram is mounted** (#4583). It pushes `down` when
`findmnt --mountpoint /var/log` does not report a `tmpfs`. Without that check, a log2ram that
refused to start showed up only as an empty `/var/hdd.log` at the next daily sweep, 18 hours
after the boot that left `/var/log` on the card.

**A `log2ram` package upgrade unmounts `/var/log` too, with no boot involved** (#8234).
The package's `prerm` runs `deb-systemd-invoke stop log2ram.service` on `upgrade`, and its
`postinst` only enables the unit and prints `Reboot to activate log2ram`. `/var/log` then stays
on the card until the next boot. The Ubuntu 26.04 upgrade did this on 2026-11-21 at 22:32 UTC,
when it replaced Azlux's `log2ram 1.7.2` with Ubuntu's `1.7.2+ds-1build1`. `PiSdHealthFailed`
then paged three times between 22:37 and 00:40 with `errors_count=0` on every line, until the
00:35 reboot remounted the tmpfs. The 2026-11-12 page had the same leg but a different cause:
log2ram's size guard refused at boot. Ubuntu's archive is the package's only source on the Pi,
so no second source can offer a higher version.

**The `log2ram` package stays held, so it upgrades only in a planned window that ends in a
reboot** (#9940). `homelab-log2ram-hold.service`, from the `pi-tuning` component, runs
`apt-mark hold log2ram` at every boot, on every reconcile run, and daily at 05:05 UTC from
`homelab-log2ram-hold.timer`. The daily run comes before `apt-daily-upgrade` at 05:20 on Saturday, the one
unattended path that installs an upgrade, because the updater runs reconcile only when a package
changes. A hand `apt-mark unhold` therefore never reaches an unattended upgrade. To check the
hold, run `ssh daniel-pi apt-mark showhold`, which lists `log2ram` beside the Docker packages.
To upgrade log2ram, run these three commands back to back on the Pi, so neither a reconcile run
nor the timer re-holds the package between them:

```bash
sudo apt-mark unhold log2ram
sudo apt-get install --only-upgrade log2ram
sudo reboot
```

The boot remounts `/var/log` as a tmpfs and re-holds the package. A new upstream version also
needs a new vendored copy of the script and a re-diff, as the `DECIDED:` marker in
`hosts/components/pi-tuning/component.yml` says.

log2ram 1.7.2 ships its logrotate stanza inside a `/etc/logrotate.d/log2ram` directory.
logrotate reads no subdirectory of `/etc/logrotate.d`, so the pi-tuning component ships the
stanza as `/etc/logrotate.d/homelab-log2ram`. An upgrade that ships
`/etc/logrotate.d/log2ram` as a file gives logrotate two stanzas for
`/var/log/log2ram.log`, which fails the logrotate run. To prevent that, drop
`homelab-log2ram` from the component in the change that vendors the new version.

Three things about the integrity verdict:

- **`/var/hdd.log` is the load-bearing tree.** `/var/log` is the RAM tmpfs, rewritten from RAM
  on every rotation; `/var/hdd.log` is the copy on the card and the destination of the sync
  that corrupted 37 files in #2694. Running the sweep against the live Pi on 2026-09-27 found
  37 of 144 failing, every one of them under `/var/hdd.log` and none under `/var/log`. A
  `/var/log`-only sweep read green through all of #2694.
- **It is daily, not every 5 minutes.** 1.7s wall (1.44s user) over 144 files and 9.7 MB warm,
  about 13s with the SD-side copies cold, measured by running the script on the Pi. At the
  heartbeat's cadence that would be about 8 min/day of CPU and 2.8 GB/day of reads.
- **A file count below `optimize_pi_gz_integrity_min_files` is itself a `down`.** `gzip -t`
  over no files exits 0, so without the floor a moved root or a logrotate change turns the
  check green forever.

The verdict lives under `/var/lib`, not `/var/log`: a verdict in the tmpfs is gone after a
reboot, and the heartbeat would then report a missing verdict for up to a day.

## Log shipping

The Pi's logs reach `loki-homelab` through a second `rsyslogd`, `homelab-log-forwarder.service`
(`hosts/components/pi-log-forwarder/component.yml` has the design). It replaced a Grafana
Alloy container on the operator's ruling of 2026-12-21 (#12751).

- **What Alloy cost.** On 2026-12-21 at 21:15 UTC its cgroup held 36.0 MB of RAM and
  94.5 MB of swap, and had read 92.7 GB from the SD card in 37.6 h, 685 KB/s.
- **What the forwarder is expected to cost.** On daniel-server, the same rsyslog release ran
  the rendered configuration at 5.3 MB of resident memory, and its push helper at 4.1 MB. The
  proportional set sizes were 2.0 MB and 0.5 MB. Each push also runs one `curl` for its
  duration. The unit's `MemoryMax=48M` is a containment cap.
- **What went with Alloy.** The `loki_write_*` counters, which said how many of the Pi's lines
  the shipper dropped, have no successor. The forwarder retries a refused push until Loki
  takes it, and Loki counts what it discards (`LokiDiscardingEntries`).

## Container-recovery heartbeat

Nothing outside the Pi reads its Docker state, and no container publishes a port, so none has a
liveness monitor outside the Pi. `autoheal`, which restarts unhealthy containers, dies silently: the Pi's
containers then stop recovering.

`pi-recovery-health.sh.j2` (`homelab-pi-recovery.timer`, every 5 minutes) watches **every container the
host deploys** — each `compose_services` entry, plus `docker-proxy-lifecycle`, which is a service inside autoheal's
compose file rather than a list entry. It reads `docker ps` against the real socket
through the docker group, so it still reports docker-proxy-lifecycle's own death, and writes its verdict
to `pi-recovery-health.prom`. Any one container down is a failing verdict, which
`PiRecoveryFailed` pages; a dead timer or host trips `PiRecoveryNotReporting` after 900
seconds. The script pushed to a Kuma monitor until M6 batch B5's Cutover-2, and B5's token PR
retired its push token a week later. The set was autoheal and
docker-proxy alone until #1910: the same failed start reaches every container.

**It also restarts what it finds dead**, and still pushes `down` for that cycle.
`restart: unless-stopped` covers a container whose process exits, not one whose *create* fails
at the OCI runtime — the failure this box actually produces under memory pressure. On
2026-08-29 autoheal died with `Timeout waiting for systemd to create scope`, sat at
`RestartCount 0`, and stayed down about 50 minutes until a human ran `docker start`. Detection
was never the gap. Reporting `down` on a cycle that had to intervene is what keeps an
auto-restart loop visible: pushing `up` after a successful restart would make a container
crashing every 5 minutes read green forever. The script's `# DECIDED:` marker carries the
re-proposal that was declined.

**The DOWN line names why**, from `docker inspect` read BEFORE the `docker start`:
`not running: autoheal [status=exited exit=137 finished=<ts> error=<daemon text>]`. The restart
(or the next deploy's recreate) erases that state, the journal here rotates in about a day
under `SystemMaxUse=40M`, and `/var/log/pi-health/health.log` rotates daily on log2ram — so
the heartbeat's own line, shipped to Loki under `job="syslog"`, is the only record of a Pi container
failure that survives a week (#1912). `State.Error` is flattened to one line and capped at 300
characters so it cannot split the record the alert parser reads.

**When dockerd itself is gone** — `docker version` does not answer, or every watched container
read `inspect failed` — the reason is the daemon's, so the line carries
`; dockerd: <newest non-info journalctl -u docker lines>`: systemd's `Main process exited` and
`Scheduled restart job` lines, plus dockerd's own `level=error`, capped at 400 characters
(#1922).
Not `journalctl -p warning`: dockerd's stderr lands at journal priority 6 whatever its
`level=` says, so a priority filter returns nothing. This is the only path a daemon-level
failure reaches Loki by, because the Pi ships only the journal's warning-and-above lines.

### Why the watch set is the deploy list

The set is derived from `compose_services`, never hardcoded, so a new Pi service joins it on the
next deploy. It is the deploy list rather than `docker ps -a --filter status=exited`, which is
what keeps the heartbeat from resurrecting a deliberate `docker stop` every 5 minutes. One
`docker start` per watched container per cycle is the whole action: never `docker restart`,
never a recreate, never a `docker rm`, never a pull, and nothing at all on daniel-box or
daniel-server.

### Disarming it

`optimize_pi_recovery_restart_enabled` arms the timer and ships `true` — the heartbeat has
restarted failed-create containers since #1910, so a default-off flag would have the next
install stop a live check. Setting it `false` drops the timer's enable link from the next
`homelab-daniel-pi` version. Reconcile stops a timer whose link the new manifest dropped, so the
timer stops on that install with no reboot, and stays stopped when its unit file changes later.
The script and both units stay installed, so one cycle can still be run by hand with
`sudo systemctl start homelab-pi-recovery.service`.

To disarm it:

1. Set `optimize_pi_recovery_restart_enabled: false` in `hosts/daniel-pi/vars.yml`,
   which beats the component default, and merge.
2. Let the updater install the version without the link. Until H3.9b arms the updater's timer,
   start it by hand on the Pi with `sudo systemctl start homelab-updater.service`.
3. Check with `systemctl list-timers homelab-pi-recovery.timer` on the Pi, which lists nothing
   once the timer is stopped.

A `sudo systemctl stop`-style edit on the host is undone by the next install that still ships
the link; the flag is not. Detection and remediation share one script, so disarming the restart
also ends the heartbeat: `PiRecoveryNotReporting` fires 15 minutes after the timer stops. That
is the intended signal, not a second fault.

## The durable health log

Both token heartbeats leave a record at `/var/log/pi-health/health.log`, which the Pi's
log forwarder (`hosts/components/pi-log-forwarder/`) ships under `job="syslog"`. Kuma kept only current state when this landed, so without
it a DOWN that cleared was gone. The file's lines are the Pi's only entries in
`{job="syslog"} |= "status=down"`.

Two independent gaps kept daniel-pi out of that view, and closing either alone would have
changed nothing: the crons emitted no `status=` token, because `kuma-push-lib.sh`, since
deleted by #7109, called `logger` only when the *push* failed, and there was no path to Loki
for it anyway, because
rsyslog is masked on this host. A file plus a static log source needs no new daemon, and
carries about 576 lines/day where the whole journal would be about 38k.

**The timestamp format is load-bearing**: `_SYSLOG_LINE_RE` wants exactly two whitespace-free
tokens before the tag, so the scripts emit `date -Is`, which is one token. Traditional syslog
format is four tokens and parses as nothing.

Adding this stream meant excluding it from monitor-bridge's Loki file-tail arm
(`machine!="daniel-pi"` in `LOKI_STREAM`) — a Pi stream under `job="syslog"` would otherwise
stop a total cluster file-tail outage from ever reaching that arm's zero threshold.

### The journal's warnings reach Loki through the same file source

The journal lives in log2ram's tmpfs, so a hard reboot or a power loss erases
everything since log2ram's last daily sync. On 2026-11-22 the Pi swap-thrashed
for four hours and rebooted at 00:36, and no kernel, OOM or systemd line from
that window survived anywhere (#10005).

`homelab-pi-journal-warnings.timer` runs every minute. Its service runs
`journalctl -b -p warning --cursor-file=…` and appends the new lines to
`/var/log/pi-health/journal.log`, inside the log forwarder's glob, so it ships
them with the verdict lines. `-o short-iso` writes the two-token prefix
`_SYSLOG_LINE_RE` reads, and the parser ignores a line with no `status=` token.
The warning floor holds about 100 lines and 8 KB a day. The notice floor is
about 1,440 lines a day, mostly the heartbeats' own stdout.

- **The cursor sits in `/run`, and every run passes `-b`.** A cursor kept on the
  SD card would point into the journal log2ram restored from its last sync,
  which no longer holds the boot that was lost. The first run after a boot
  ships that boot's warnings so far. The copy writes nothing to the SD card.
- **The log forwarder reads no journal.** It tails files alone, so the copy above is
  the one path a journal line takes.
- **The journal stays on the tmpfs.** A journal on the card would sit outside
  the log2ram size guard that the caps above are sized against, and would write
  the card every sync interval.
- **Lost read access fails the unit.** Without access to the system journal,
  `journalctl -q` prints only the service user's own journal and exits 0. An
  `ExecStartPre=` opens `system.journal` with `head -c0`, so the unit fails
  instead and `systemd-units-check` reports it. Do not swap in `test -r`: the
  Pi's `test` comes from `coreutils-from-uutils`, ignores the journal's ACL and
  reports the readable file as unreadable.
- **The window it cannot close** is the last minute before a hard reboot, plus
  the log forwarder's 15s batch wait.
- **dockerd's lines are not in it.** dockerd writes to stderr at priority 6, so
  `pi-recovery-health`'s DOWN record stays the copy of the daemon's failure
  lines.

To read the lines, query
`{machine="daniel-pi", filename="/var/log/pi-health/journal.log"}`: the log
forwarder labels each stream with the path it tails.

**Two steps activate a new heartbeat**: the Pi installs the `homelab-daniel-pi` version that
ships it, and `promote` publishes the `observability` rules that read its verdict. Do both close
together, or the fresh `NotReporting` rule pages until the first heartbeat lands.

## Resolver

A static `/etc/resolv.conf`, rendered from the SHARED
`hosts/components/pi-resolver/templates/resolv.conf.j2` that daniel-box also uses, lists the cluster
Pi-hole first and a public resolver behind it, and systemd-resolved is disabled. Before this
the DHCP lease's ISP resolvers answered everything, including every internal
`*.local.<domain>` name — those resolve publicly via the Cloudflare wildcard, so the private
hostnames were leaving the LAN.

**The order is the entire mechanism.** `resolv.conf(5)` queries nameservers in the order
listed, and the `rotate` option — deliberately unset — is the one that would stop a client
always trying the first listed server first. So the Pi falls through to the public resolver while
Pi-hole is unreachable and returns to it on the very next query, automatically, in both
directions, with no daemon watching anything.

**HISTORY — the resolved drop-in.** This replaced PR #693's resolved drop-in, which did not work. systemd-resolved treats its `DNS=` list as interchangeable peers, so `Current DNS Server` flipped between 1.1.1.1 and 10.0.0.243 unprompted within minutes of that deploy. Disabling resolved also removes the LINK scope a drop-in could not reach.

**Running containers keep the old resolver until they restart.** Docker's embedded resolver pins
its upstreams at container START, so a changed host resolv.conf leaves every running container
forwarding to whatever was there before. Nothing goes unhealthy and no monitor fires: on the
2026-09-01 cutover the Pi's log shipper stopped resolving its Loki push URL and nothing else
changed. Until H7.25 the role restarted the running containers whenever it rewrote resolv.conf.
The package does not, so after a change to the file the operator restarts the Compose project
(`docker compose up -d --force-recreate`) or the containers recreate on their next `up`. A restart
is enough, since Docker regenerates the container's file from the host's on start.

**The cost:** one 2s timeout per lookup while Pi-hole is down, because `attempts` counts rounds
over the whole list rather than retries per server, and no DNS cache, since resolved's is gone
and nothing else on this host caches. Verify with a marked query: the Pi is not a k3s node, so
it has no flannel SNAT and must appear in Pi-hole's client list as its LAN address rather than
a `10.42.x` one.

**The Pi's own name never reaches that resolver.** `sudo` resolves the local hostname on every
invocation, and the Pi's image shipped no `/etc/hosts` line for it — so the lookup fell through
to the Pi-hole VIP above and every `sudo` printed `unable to resolve host daniel-pi: Name or
service not known` (2026-09-27, #2724). During a cluster or Pi-hole outage that lookup waits on
the resolver timeout first, which is exactly when an operator needs this host. The
`pi-resolver` component now declares `127.0.1.1 <hostname>` through the line arm, bringing the Pi
up to what daniel-server and daniel-box already carry.

**cloud-init does not own that file here**, checked on the live host 2026-09-27:
`manage_etc_hosts` is set in neither `/etc/cloud/cloud.cfg` nor `/etc/cloud/cloud.cfg.d/`, and
cloud-init defaults it to False, which makes the `update_etc_hosts` module in
`cloud_init_modules` a no-op — `/etc/hosts` was last written on the image build date. So the
line survives a reboot.

## Why a zram change reboots the Pi

The `Restart ZRAM` handler that used to restart the device live swapoffs it onto the SD
swapfile, and on this box that takes longer than systemd's 90 s stop timeout. On 2026-09-18 the
swapoff was killed half-way, the device stayed active at the old size, the start half failed
with the device still in use, the unit read `failed`, and 150 MB of swap sat on the SD card at
memory PSI `full avg60` 42% until a reboot. The task comment carries the numbers.

## Unattended compose pull (H5.4)

Measured on 2026-10-25, when the Pi's unattended updater pulled the `pi-canary` image bumped in #6233. The run ended at 1792897045 (02:57:25 UTC, `homelab_compose_up_timestamp_seconds`) and lasted 51 s (`homelab_compose_up_duration_seconds`). It started at 1792896994, so the query window is 6m. Every figure comes from Prometheus on the `node-pi` job.

| Figure | Value | Query |
|---|---|---|
| Highest 5-minute memory PSI `full` over the run | 0.1112 (11.1%) | `max_over_time(rate(node_pressure_memory_stalled_seconds_total{job="node-pi"}[5m])[6m:1m] @ 1792897045)` |
| Lowest `MemAvailable` over the run | 129097728 B | `min_over_time(node_memory_MemAvailable_bytes{job="node-pi"}[6m] @ 1792897045)` |
| Lowest `MemAvailable` over the 24 h before the start | 98906112 B | `min_over_time(node_memory_MemAvailable_bytes{job="node-pi"}[24h] @ 1792896994)` |
| Highest 5-minute swap-in rate over the run | 447.2/s | `max_over_time(rate(node_vmstat_pswpin{job="node-pi"}[5m])[6m:1m] @ 1792897045)` |
| Run duration | 51 s | `homelab_compose_up_duration_seconds{host="daniel-pi"}` |

The swap-in rate sits beside a daily rate of 136-181/s.

**Verdict:** the PSI `full` is below the 20% threshold, and the run minimum of `MemAvailable` stays above the 24 h minimum. The Pi's updater timer is unchanged.

Query each figure on its own. PromQL `or` drops a series whose labels match one already returned, and the timestamp and duration series carry identical labels, so a combined query returns only one of them.

## Updater memory peaks (H3.6)

The operator measured these on 2026-11-02, between 01:00 and 01:08 UTC (#5206). Each run went through `systemd-run --wait --pty -p MemoryAccounting=yes sh -c '<command>; cat /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/memory.peak'`. The shell reads the unit's own cgroup peak after the command exits, while the cgroup is still alive.

| Run | `memory.peak` | systemd's summary line |
|---|---|---|
| `apt-get -d -y dist-upgrade` (the baseline) | 95223808 B (91 MiB) | `Memory peak: 1.0M` |
| `/usr/lib/homelab/homelab-updater`, the common path | 114147328 B (109 MiB) | `Memory peak: 332.0K` |

**Don't take the peak from systemd 255's summary line on this host.** The summary under-reports by two orders of magnitude, which is why H3's plain `systemd-run --wait` command is not enough. The memory controller itself works: `cgroup.controllers` lists `memory`, and `system.slice/memory.peak` read 347 MB the same night. The common-path run fetched only the homelab `InRelease` and its 28.6 kB `Packages` list. It took 2 min 30 s and 41 s of CPU.

**Verdict: the fallback applies.** H3's rule triggers when the common path peaks above a quarter of the baseline, which here is 23.8 MB. The common path peaked at 114 MB, above the baseline itself. On a board with 167 MB available, that path runs up to 80 times a day. The install path and the full-update path stay unmeasured, because the rule has already fired and neither can be triggered on demand. Both figures are cgroup peaks, so both count the page cache the run charged.

Prometheus on the `node-pi` job shows the pressure over the 01:00-01:08 window, which spans both runs:

| Figure | Value | Query |
|---|---|---|
| Highest 5-minute memory PSI `full` | 0.2101 (21.0%) | `max_over_time(rate(node_pressure_memory_stalled_seconds_total{job="node-pi"}[5m])[8m:1m] @ 1793581680)` |
| Lowest `MemAvailable` | 137916416 B | `min_over_time(node_memory_MemAvailable_bytes{job="node-pi"}[8m] @ 1793581680)` |
| Lowest `MemAvailable` over the 24 h before | 107053056 B | `min_over_time(node_memory_MemAvailable_bytes{job="node-pi"}[24h] @ 1793581200)` |

## Updater poll memory peak (#7065)

`homelab-updater-poll` runs every 15 minutes on the Pi, so its common path has to stay far below H3's
threshold of a quarter of the apt baseline, 23.8 MB. An agent measured it on daniel-pi on
2026-11-03 at about 20:30 UTC, with `homelab-daniel-pi` 0.6721+g11375cb8d4e9 both published and installed.
That is the common path: one fetch of the 32 kB `Packages.gz`, the version loop, then an exit
before any `systemctl` call.

The run was unprivileged, through the operator account's user manager, with the script's state
moved under `/tmp` by `HOMELAB_ROOT`. Each of three runs went through `systemd-run --user --wait
--pipe -p MemoryAccounting=yes` on a wrapper that ran the script and then read its own cgroup's
`memory.peak`, the same reading H3.6 took above.

| Run | `memory.peak` |
|---|---|
| 1 | 17829888 B (17.0 MiB) |
| 2 | 6598656 B (6.3 MiB) |
| 3 | 13373440 B (12.8 MiB) |

`/usr/bin/time -v` on a fourth run reported a maximum resident set of 10496 kB for the largest
single process and 1.22 s of wall time.

The operator then took the root peak on 2026-11-03 at about 23:00 UTC, the way H3.6 measured the
updater, with `homelab-daniel-pi` 0.6731+ga4d5def5fa1e installed and already recorded as triggered.
That run also took the common path:

```bash
sudo systemd-run --wait --pty -p MemoryAccounting=yes sh -c '/usr/lib/homelab/homelab-updater-poll; cat /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/memory.peak'
```

| Run | `memory.peak` | systemd's summary line |
|---|---|---|
| Root, under `system.slice` | 11931648 B (11.4 MiB) | `Memory peak: 392.0K` |

**Verdict: the 15-minute interval stays.** The root peak is 50% of the 23.8 MB threshold and 10%
of the updater's 114 MB common path. It is one run, and the unprivileged runs of the same path
reached 75% of the threshold, so the margin is about a quarter to a half of the threshold rather
than an order of magnitude. Every reading is under the threshold. Like H3.6's figures, these are
cgroup peaks that count the page cache the run charged. The cause of the spread from 6.3 to
17.0 MiB is unmeasured. The 10 MiB resident figure does not bound it, because that figure covers
one process and the cgroup also holds `sh`, `curl`, `gzip`, `awk` and `dpkg`.

The measured script downloaded and parsed the index on every run. The shipped one asks for it
only if it changed, so a run with nothing new published skips both.

The trigger path is unmeasured. It adds one `systemctl start --no-block` to the common path and
runs once per published version, so it does not repeat every 15 minutes the way the common path
does. Measuring it means running the command above between a publish and the poll's next fire.

If a later root peak reaches the threshold, lengthen the poll's `OnUnitActiveSec=` first. The
daily fire bounds the wait whatever the poll's interval.

The first live publish confirmed the trigger on 2026-11-03. The poll logged
`homelab-daniel-pi 0.6731+ga4d5def5fa1e is published over 0.6730+g35edf86f1457` at 22:51:22 UTC,
`homelab-updater.service` ran until 22:58:22 UTC with no manual start, and
`homelab_host_applied_info{host="daniel-pi"}` reads that version.

## The load spike after each package install (#8610)

After AIDE left the Pi on 2026-11-12, every `PiLoadHigh` episode began 9 to 20 minutes after a
`homelab-daniel-pi` publish, inside the updater run that installed it. The load is blocked
tasks, not CPU. Prometheus read `node_procs_blocked` at 13 to 20 in four of five episodes and
`node_procs_running` at 4 to 10. `sar -q` at 04:00:06 on 2026-11-14 read 11 blocked tasks and an
empty run queue. `Nice=` and an idle IO class therefore lower none of it. Only less disk reading
does.

`dump-acct` over `/var/log/account/pacct*` named four parts of every install run:

| Step | Cost per run | Change |
|---|---|---|
| The kernel check of `needrestart`, inside the `apt` lock | 4 `vmlinuz-get-version` runs, 23-124 s of a 35-255 s `needrestart` run | `$nrconf{kernelhints} = 0` in `/etc/needrestart/conf.d/50-homelab.conf` |
| The line arm of `homelab-reconcile`, one `dpkg -S` per path | 19 calls, 51.5 s at 03:59 on 2026-11-14; 13.1 s on an idle Pi | one `dpkg -S` naming every path: 0.6 s on an idle Pi |
| `homelab-rkhunter-propupd` | about 4,800 `rkhunter` and 2,800 `grep`/`sed`/`tr` processes, about 60 s CPU | none here: filed as #8650 |
| `apt-get install` | about 26 s CPU | none |

At 03:52 on 2026-11-14, `needrestart` held the `dpkg` lock from 03:55:15 to about 03:59:30. That
outlasted `homelab-reconcile-wait.service`'s 5-minute limit, so the wait failed with a timeout.
`50-motd-news`' `cloud-id` ran 321 s beside it and was not seen in any other episode.

## The tools package and the apt archive cache (#8883)

Until #8883 the `arm64` build of `homelab-tools` carried every host's pinned binaries. Read on
daniel-pi on 2026-11-15:

| Reading | Value |
|---|---|
| The `arm64` build `0.7669+g4412d38f9da0`, as the homelab `Packages` index lists it | a 119 MB download, 349 MB installed |
| `homelab-tools_*_arm64.deb` files under `/var/cache/apt/archives/` | 4, about 475 MB |
| The updater run of 20:09 that upgraded `homelab-tools` | 11.6 CPU s in the `http` method of apt, 10.9 s in `dpkg-deb`, 13 s in one `dpkg` |
| A run that installs the host package alone | about 1 s |

Two changes follow. The `arm64` build ships only `sops` and `node-exporter`, the two tools the
Pi's packages name by path: `tools_on` in `hosts/packages/homelab-tools/package.yml` lists them.
The file `/etc/apt/apt.conf.d/60homelab-pi-archives` sets two apt options:

- `APT::Keep-Downloaded-Packages "false"` makes `apt-get` delete each deb once it is installed.
  `apt-get` keeps them by default, and only the `apt` command deletes them.
- `APT::Periodic::CleanInterval "1"` makes `apt-daily-upgrade.service` run `apt-get clean`
  after every unattended upgrade, which runs on Saturday. It removes the debs the cache held
  before this change and whatever a failed install leaves. The daily `apt-daily` run downloads
  pending upgrades, so their debs wait in the cache for up to a week.

apt reads `/etc/apt/apt.conf.d` once, when it starts. The `apt-get` run that installs the file
keeps every deb it downloaded, its own `homelab-daniel-pi` included. Read on daniel-pi at 23:07
UTC on 2026-11-15, the cache held 88 homelab debs, 596 MB (#8933). `homelab-tools` 0.7708
installed at 23:03:00, and the `homelab-daniel-pi` 0.7708 that ships the file installed at
23:03:09, in the same updater run. The option takes effect from the next `apt-get` run. Every deb
cached before it clears at the first `apt-daily-upgrade.service` run after the file lands.

Both halves held on daniel-pi (#8933):

- The daily clean drained the backlog. Between 05:16 and 05:46 UTC on 2026-11-16 the root
  filesystem's free space rose by 747 MB, as `node_filesystem_avail_bytes` reads it.
- The updater's `apt-get` deletes the debs it installs. It installed `homelab-daniel-pi` at
  15:17:13 and 16:35:48 UTC on 2026-11-19, after that day's clean, according to
  `/var/log/dpkg.log`. At 17:46 UTC that day `/var/cache/apt/archives/` held no deb.

`apt-get` and `apt` share one install path in `libapt-private`, which reads
`APT::Keep-Downloaded-Packages`. Only the default differs: `libapt-pkg` sets
`Binary::apt::APT::Keep-Downloaded-Packages` to `false` for the `apt` command alone. The
updater needs no cleanup step of its own.

The weekly autoclean (`APT::Periodic::AutocleanInterval "7"`) never removed a homelab deb. It
deletes only a deb whose version no index lists, and the homelab index lists every version the
pool holds.

## The 30-minute start timeout of reconcile on the Pi (#7490)

`homelab-reconcile.service` on daniel-pi reached its `TimeoutStartSec=30min` at 00:22 UTC on
2026-11-05 and at 16:23 UTC on 2026-11-06. The second timeout made the updater write its hold,
and `HostReconcileFailed` fired from 16:45 to 20:44 and from 21:04 to 22:47 that day. The journal
could not name the slow action, so reconcile gained a `starts` and a `took <N>s` line around every
command it calls (`docs/deploy/host-packages.md`, *Clearing a host's hold*).

The timing named the wait for the `dpkg` lock. The `DPkg::Post-Invoke` hooks of apt held the
lock for 179 s to 206 s after `dpkg` finished, and reconcile waited inside its own limit: the wait
was 70% to 76% of each run (#7648). Since 2026-11-08 `homelab-reconcile-wait.service` waits first, under
its own 5-minute limit, so the 30-minute limit starts once the lock is free. The line arm's
`dpkg -S` calls then became one call that names every path (#8610, the table above).

The margin held under the worst hook seen. At 03:52 on 2026-11-14 `needrestart` outlasted the
wait unit's limit, and reconcile still finished inside its own: `HostReconcileFailed` did not
fire. The two runs left in the Pi's journal on 2026-11-22, at 12:21 and 13:09 UTC, took 16 s and
15 s. Their slowest commands were the batched `dpkg -S` at 2.1 s and 4.6 s, and `ufw` at 0.6 s to
1.3 s a call.

The issue's check, two weeks of package updates with no timeout, ran from Prometheus, not the
journal:

| Reading, 2026-11-07 13:00 to 2026-11-22 13:00 UTC | Value |
|---|---|
| Versions `homelab_host_applied_info{host="daniel-pi"}` reported | 85 |
| `HostReconcileFailed` episodes on daniel-pi | 1, 22:27 to 22:37 on 2026-11-12 |
| Cause of that episode | The users arm refused `node_exporter` at uid 999 when 8f1029aad declared 904. daniel-box held at 22:02 on the same refusal for its own users. |
| End of that episode | `homelab_host_update_success_timestamp_seconds` reads 22:37:06, after the renumber and `--clear-hold` |

A timeout shows in Prometheus only as the hold an updater run writes. A reconcile that timed out
outside an updater run, such as after a hand `apt upgrade`, leaves no series, so this reading
bounds the updater path alone.

The journal could not answer the check. journald keeps 32 MiB in 1 MiB files, about five days on
the Pi. An agent session reads only the active file, because the archives are root-only, and the
Pi ships no notice-level journal line to Loki. #9926 tracks that gap.

## See also

- `hosts/components/pi-heartbeats/CLAUDE.md` — the container-recovery contract.
- [Security tools](security-tools.md) — the triage rows for `sar`, `lastcomm` and `ausearch`,
  whose retention the log RAM budget caps.
