# `hosts/components/pi-tuning`

## The weekly unattended upgrade's limits on daniel-pi0

The drop-in `hosts/components/pi-tuning/units/apt-daily-upgrade-dropin.conf` caps the run's
memory, card reads and CPU share, and the timer drop-in runs it on Saturday at 05:20 UTC.
`docs/hosts/pi-host-tuning-record.md` has the measurements behind each value.

The run installs kernel packages too, and the weekly reboot boots the new kernel. The service drop-in
orders the run before `homelab-reboot.service`, so the reboot waits for it
(`hosts/lib/tests/host_baselines/test_pi_unattended_upgrade.py::test_the_weekly_reboot_waits_for_a_running_upgrade`).

The apt drop-in `hosts/components/pi-tuning/templates/apt-minimal-steps.conf` sets
`Unattended-Upgrade::MinimalSteps "false"`
(`hosts/components/pi-tuning/component.yml:DECIDED: daniel-pi0's unattended upgrade runs with MinimalSteps off`).
The run then installs in one dpkg step instead of re-solving the apt cache from swap before
each small step. The shared `unattended-upgrades` component leaves daniel-box and
daniel-server on the default
(`hosts/lib/tests/host_baselines/test_pi_unattended_upgrade.py::test_only_daniel_pi_runs_the_unattended_upgrade_without_minimal_steps`).
An interrupted run can leave more packages half-configured than with `MinimalSteps` on, and
`sudo dpkg --configure -a` on daniel-pi0 repairs them.
