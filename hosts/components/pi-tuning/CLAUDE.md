# `hosts/components/pi-tuning`

## Autonomous-role contract (homelab-log2ram-hold re-applies an apt hold with no human in the loop)

- **Scope:** the dpkg hold on the `log2ram` package on daniel-pi0. Nothing else: the unit never
  upgrades, installs or removes a package.
- **Mode:** the enable links in this package arm the service at boot and the timer daily at
  05:05 UTC. Dropping both links from a package version, or reverting this component, stops the
  re-hold on the install that drops them. The hold itself stays until an operator lifts it.
- **Authoritative sources:** `apt-mark showhold log2ram`, and whether dpkg lists log2ram as
  installed (`/var/lib/dpkg/info/log2ram.list`).
- **Abort valves:** a Pi without log2ram skips the unit, and a package that is already held skips
  the `apt-mark hold` call, so the steady state changes nothing and takes no dpkg lock.
- **Required evidence:** `journalctl -u homelab-log2ram-hold` on daniel-pi0, and
  `apt-mark showhold` listing `log2ram`. An unplanned upgrade that got through still pages as
  `CheckFailed` for `pi-sd-health`, because `/var/log` stops being a tmpfs.
- **Next-run review:** a failed run means `apt-mark` could not take the dpkg lock within 60
  seconds. The next boot or 05:05 run retries it. `docs/hosts/pi-host-tuning-record.md` has the
  planned-upgrade steps that lift the hold.

## Autonomous-role contract (log2ram syncs /var/log to the card before each unattended upgrade)

- **Scope:** one log2ram write, `systemctl reload log2ram.service`, as the first step of
  `apt-daily-upgrade.service` on daniel-pi0. It copies the `/var/log` tmpfs to
  `/var/hdd.log` on the SD card and rotates the journal, as log2ram-daily's 23:55 write does.
- **Mode:** the `apt-daily-upgrade.service` drop-in arms it on every upgrade run, Saturday at
  05:20 UTC plus up to 10 minutes. Dropping the drop-in from a package version leaves only the
  23:55 write.
- **Authoritative sources:** `/var/log/log2ram.log`, which gains one sync before each upgrade
  run, and the mtime of `/var/hdd.log/log2ram.log`.
- **Abort valves:** the `-` prefix lets the upgrade run when the write fails, as it does while
  log2ram.service is inactive.
- **Required evidence:** `journalctl -u apt-daily-upgrade` on daniel-pi0 shows the reload before
  the upgrade, and after a reset `/var/log/apt/history.log` keeps the entries up to that run.
- **Next-run review:** a failed write leaves a non-zero ExecStartPre line in that journal; the
  next Saturday's run and the 23:55 write retry it. Each write adds a journal archive, so
  `60-homelab-pi.conf` sizes `SystemMaxFiles` for five a day.

## Autonomous-role contract (the log2ram start deletes the card's active journal files)

- **Scope:** `system.journal` and `user-????.journal` under `/var/log/journal` on daniel-pi0,
  while it is still the card's copy. No archive, and no other log.
- **Mode:** the `ExecStartPre` in `units/log2ram-dropin.conf` runs it at each `log2ram.service`
  start. Dropping that line from a package version stops it at the next boot.
- **Authoritative sources:** `/run/systemd/journal/flushed`, which journald creates when it
  starts writing under `/var/log`.
- **Abort valves:** with that file present nothing is deleted, so a restart of log2ram mid-boot
  keeps the present boot's files. The `-` prefix lets log2ram start when the removal fails.
- **Required evidence:** after a boot, the `Sequential number ID` that `journalctl --header`
  prints for `system.journal` differs from the one the earlier boot's archives carry in their
  names.
- **Next-run review:** nothing needs an undo. The files hold nothing that log2ram had saved on
  purpose.

## The weekly unattended upgrade's limits on daniel-pi0

The drop-in `hosts/components/pi-tuning/units/apt-daily-upgrade-dropin.conf` caps the run's
memory, card reads and CPU share, and the timer drop-in runs it on Saturday at 05:20 UTC.
`docs/hosts/pi-host-tuning-record.md` has the measurements behind each value.

The apt drop-in `hosts/components/pi-tuning/templates/apt-minimal-steps.conf` sets
`Unattended-Upgrade::MinimalSteps "false"`
(`hosts/components/pi-tuning/component.yml:DECIDED: daniel-pi0's unattended upgrade runs with MinimalSteps off`).
The run then installs in one dpkg step instead of re-solving the apt cache from swap before
each small step. The shared `unattended-upgrades` component leaves daniel-box and
daniel-server on the default
(`hosts/lib/tests/host_baselines/test_pi_unattended_upgrade.py::test_only_daniel_pi_runs_the_unattended_upgrade_without_minimal_steps`).
An interrupted run can leave more packages half-configured than with `MinimalSteps` on, and
`sudo dpkg --configure -a` on daniel-pi0 repairs them.

## Autonomous-role contract (logrotate runs hourly on daniel-pi0)

- **Scope:** Ubuntu's own `logrotate.service` over `/etc/logrotate.conf`, on daniel-pi0 only.
  The `logrotate.timer` drop-in changes when it runs, never what it rotates.
- **Mode:** the drop-in replaces the packaged daily schedule with `OnCalendar=hourly`.
  Dropping the drop-in from a package version restores the daily run on the install that drops
  it.
- **Authoritative sources:** `/etc/logrotate.conf` and the stanzas under `/etc/logrotate.d`
  for what to rotate, and `/var/lib/logrotate/status` for when each log last rotated.
- **Abort valves:** a `daily`, `weekly` or `monthly` stanza still rotates once per interval, by
  its date in `/var/lib/logrotate/status`. Only a `size` stanza can rotate on more than one run
  a day, and only past its cap.
- **Required evidence:** `journalctl -u logrotate` on daniel-pi0, and the dates of
  `/var/log/account/pacct.0` and `pacct.1.gz`, which sit about nine hours apart.
- **Next-run review:** a failed run names the stanza in its journal line. A duplicate stanza for
  one log fails the run, so check `/etc/logrotate.d` for one after a package upgrade.

## Autonomous-role contract (homelab-kernel-upgrade installs kernel packages with no human in the loop)

- **Scope:** the `linux-raspi` kernel packages on daniel-pi0. The apt drop-in
  `hosts/components/pi-tuning/templates/apt-kernel-window.conf` keeps them out of the weekly
  unattended upgrade, and the unit runs `apt-get install --only-upgrade linux-raspi` and
  nothing else. `homelab-apt-autoremove` removes the old kernels on Sunday at 02:00.
- **Mode:** the timer's enable link in this package arms it,
  `estate/vars.yml:pi_kernel_upgrade_lead_minutes` before the weekly reboot's cron, which is
  Sunday at 06:00 UTC
  (`hosts/components/pi-tuning/units/homelab-kernel-upgrade.timer.j2:DECIDED: Sunday 06:00 UTC`).
  Dropping the link from a package version stops the timer on the install that drops it, and
  kernel packages then wait for a hand start of the service. Dropping the apt drop-in returns
  them to the Saturday unattended upgrade.
- **Authoritative sources:** the Ubuntu archive's `linux-raspi` version, and the installed one
  in dpkg.
- **Abort valves:** a Sunday with no kernel upgrade changes nothing. A timer start outside the
  slot, which a clock correction makes after a power loss, is skipped
  (`hosts/lib/timer_slot.py:refusal`). A hand start is not checked. The service is ordered before
  `homelab-reboot.service`, so the weekly reboot waits for a run that outlasts 07:30. The reboot's
  own slot closes 15 minutes later, so a run that ends after that boots its kernel a week later.
- **Required evidence:** `journalctl -u homelab-kernel-upgrade` on daniel-pi0, the Sunday entry
  in `/var/log/apt/history.log`, and `uname -r` after the reboot. A failed run pages as
  `SystemdUnitsFailed`.
- **Next-run review:** a failed run leaves the kernel at its old version until the next
  Sunday. Read the journal, fix the cause, then start the service by hand from a LAN session
  before a reboot.
