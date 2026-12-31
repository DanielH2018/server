# `hosts/components/pi-tuning`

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
