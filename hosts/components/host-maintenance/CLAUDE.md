# `hosts/components/host-maintenance`

## Autonomous-role contract (each job runs with no human in the loop)

- **Scope / exclusions:** reboot this host, stage firmware updates, and remove orphaned packages and
  the config remnants of removed ones. None edits the repository, the cluster or another host.
  The systemd-units check reads unit state and starts a failed job again: an Ubuntu job that a timer
  starts, or a homelab unit that carries `X-HomelabRerun=yes`. The ucf-dist check only lists `/etc`.
- **Mode (explicit and reversible):** each timer's enable link arms it; dropping the component, or
  `has_fwupd` for the firmware update, stops the timer on the install that drops it.
- **Authoritative sources:** apt's own autoremove list, the `rc` rows of `dpkg -l`, and
  fwupdmgr's refreshed LVFS metadata. The reboot reads only reconcile's
  `/run/homelab/validate-failed` flag. The systemd-units check reads `systemctl`'s failed
  units, and the ucf-dist check reads the ctime of each `*.ucf-dist` and `*.dpkg-dist` copy
  under `/etc`.
- **Abort valves:** the reboot refuses on reconcile's validation flag. The systemd-units check starts
  one job again at most once in 6 hours, and never one that names an `OnFailure=` hook.
- **Required evidence:** a `weekly-restart`, `apt-autoremove`, `dpkg-purge`, `fwupd-auto` or
  `systemd-units` line in
  the journal, the Healthchecks.io check for the reboot, and the `apt-autoremove`, `dpkg-purge`,
  `firmware-update`, `systemd-units` and `ucf-dist` textfiles.
- **Next-run review:** after a `CheckFailed` alert for `apt-autoremove`, `dpkg-purge` or
  `firmware-update`, read that job's journal lines on the host before its next run,
  and check what the run removed or staged before re-running it by hand.
