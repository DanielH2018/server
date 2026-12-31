# `hosts/components/updater-poll`

## Autonomous-role contract (the timer starts the host's updater with no human in the loop)

- **Scope / exclusions:** one conditional GET of `binary-<arch>/Packages.gz` from the homelab
  repository, and a start of homelab-updater.service. It installs nothing itself and writes only
  /var/lib/homelab-updater-poll/. The install, reconcile and their holds are the updater's.
- **Mode (explicit and reversible):** the timer's enable link in the host package arms it, and
  `updater_poll_interval` sets its period: one minute on every host, because the landing's host
  wait has one fixed limit (`scripts/deploy_tools/land_lib/host_wait.py:HOST_LIMIT_S`).
  Dropping the link from a package version stops the timer on the install that drops it, and
  homelab-updater.timer alone remains. `systemctl stop homelab-updater-poll.timer` stops it until
  the next package install. Masking homelab-updater.timer stops the poll from starting the updater
  as well, so the one lever that stops updates on a host stops both routes.
- **Authoritative sources:** the repository's URI, suite and component in
  /etc/apt/sources.list.d/homelab.sources, the file apt itself reads, and dpkg's installed
  versions. The fetched index is untrusted: the updater verifies the signed InRelease before it
  installs anything.
- **Abort valves:** the poll starts the updater at most once per published version, recorded in
  /var/lib/homelab-updater-poll/triggered, so a failed, held or lock-refused run waits for
  homelab-updater.timer instead of repeating at every poll. It skips, without recording, while
  homelab-updater.timer is masked or while homelab-updater,
  homelab-reconcile, homelab-reconcile-wait, apt-daily or apt-daily-upgrade is running (a oneshot
  reads `activating` while it runs). The poll starts the updater on a held host too, where the
  updater tries a newer host package once and refuses every other install
  (docs/deploy/host-packages.md, *What a held host still installs*). The poll does not avoid man-db's 01:00 to 03:00 window on the Pi, which the
  daily fire was placed after: it only fires the updater on a publish, and man-db holds no dpkg
  lock.
- **Required evidence, every cycle:** a notice line in the journal for every start and failed
  fetch, and one for a skip when its reason changes. The unit's result is in `systemctl status
  homelab-updater-poll.service`. A run that finds nothing to do logs nothing. A started run is
  visible as the updater's own `homelab_host_applied_info` advancing to the published version, or
  `homelab_package_installed_info` for a shared package.
- **Next-run review:** a published version that the host's series has not reached after one
  `updater_poll_interval` plus an updater run means the poll did not start the updater, or the
  run failed. Read `journalctl -u homelab-updater-poll -u homelab-updater` and
  /var/lib/homelab-updater-poll/triggered on the host before starting the updater by hand.

## daniel-box's signer starts the poll too

`homelab-repo-sign.service` starts `homelab-updater-poll.service` through `OnSuccess=` after each
run that exits 0 (`hosts/components/builder/units/homelab-repo-sign.service.j2`). daniel-box
therefore notices its own package at the publish, and the timer stays for the other hosts and as
the fallback. That start also runs in the first 15 minutes after a boot, which the timer skips.
Every valve above applies to it.

## A 304 never ends a run

The poll keeps each package's highest published version in /var/lib/homelab-updater-poll/published,
under the index's own `Last-Modified` date, and sends that date with the next request. A 304 saves
the download and the parse, and nothing else: the run still compares those versions with dpkg's.
A start that was skipped is therefore retried on the next poll, though the index has not changed.

ENFORCED: hosts/lib/tests/components/test_updater_poll_component.py, which renders the packages and
holds the paths and the enable links, and runs the script against stubs.
