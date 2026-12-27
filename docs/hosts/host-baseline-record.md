# What Every Host Runs

Every machine in the homelab runs a common set of settings and timers, which its host package
installs. `hosts/components/` holds one component per subject, such as `host-hardening`,
`host-tuning` and `host-maintenance`, and `hosts/<host>/package.yml` lists the components a host
runs. Read a component for what it does. This page covers what the components do not say on their
own.

## Tooling and Python

- **The homelab packages install the root tools.** `/usr/bin/uv`, `/usr/bin/vale`, `/usr/bin/flux`
  and `/usr/bin/dyff` are one-line wrappers around the `homelab-tools` binaries. The
  `worktree-holders` component ships the root-run scan for who holds a worktree.
- **The dotfiles repo installs the per-user uv, prek and Python.** Its `tools.toml` pins the three,
  and this repo holds no second pin of uv or prek. Vale's copies are in `homelab-tools` and CI, and
  `tests/repo/ci_workflows/test_vale_matches_the_ci_pin.py` holds them together.
- **Bump `host_python_version` in the dotfiles repo first.** `estate/vars.yml` holds the pin. Some
  units, such as `homelab-mkv-attachment-repair`, run `uv` with `--no-python-downloads` as the
  deploy user. A bump merged first leaves them naming a Python the host does not have. To bump it:
    1. Land the `python` pin in the dotfiles repo.
    1. Run `chezmoi apply` on daniel-box and daniel-server.
    1. Run `~/.local/bin/uv python list --only-installed` on each.
    1. Merge this repo's bump.

No test can hold the two pins equal, because the dotfiles repo is not in this tree.

## SSH, UFW and sudo

### SSH

sshd reads two drop-ins from the `sshd` component. `10-homelab.conf` holds the settings, and
`90-homelab-match.conf` holds the `Match` block for the operator account.

- sshd keeps the first value it reads. `10-` sorts before cloud-init's `50-cloud-init.conf`.
- The `Match` file sorts last, so its block cannot reach a setting in another drop-in.
- A reload runs `sshd -t` first.
- `hosts/lib/tests/host_baselines/test_pi_sshd_apt_and_tuning.py` runs `sshd -T` over both
  drop-ins, for the operator account and for another user.
- rkhunter reads only the main `/etc/ssh/sshd_config`, never a drop-in.

**The `Match` block sets `AllowTcpForwarding all`, not `local`.** It also sets
`AllowStreamLocalForwarding remote` and `StreamLocalBindUnlink yes`. The clipboard bridge forwards
a Unix socket in reverse. sshd refuses every remote forward under `local` before it reads
`AllowStreamLocalForwarding`. The two refusals log differently:

| The log says | Refused by |
|---|---|
| `to remote forward to path ... but the request was denied` | The permission check above |
| `Server has disabled port forwarding` | The forwarding allowlist |

### UFW

The `ssh-firewall` component declares two SSH rules, `lan-ssh` and `ssh-limit`. Both are marked
`keep`, so no revert removes them.

- **The LAN allow sorts above the SSH limit rule.** UFW takes the first matching rule, so an allow
  below the limiter does nothing. `hosts/tests/host_config/test_ssh_rate_limit_lan_exempt.py` holds
  the order.
- **The LAN is exempt from the limit on purpose.** `limit` rejects a source at 6 connections in 30
  seconds on a rolling window, successful ones included, so retries keep the block open. Key-only
  login is what answers a password attack.
- Other components declare their own rules, such as the k3s join rules in `k3s-server` and
  `k3s-agent`.
- `homelab-reconcile` sets a UFW default policy only where it differs. Running `ufw default` on a
  k3s node reloads the ruleset under kube-router, which enforces the cluster's network policies.

**UFW owns a second sysctl file, `/etc/ufw/sysctl.conf`,** and applies it again on every
`ufw enable` or `reload`. Ubuntu ships it with `log_martians=0`. The `host-tuning` component sets
both `log_martians` lines there to 1, so UFW does not undo the value in its own sysctl drop-in.

### sudo

**The sudo credential cache lasts 60 minutes per terminal.** `/etc/sudoers.d/10-timestamp` sets
only `timestamp_timeout=60`. sudo-rs, which Ubuntu 26.04 selects, refuses `timestamp_type=global`,
so a command without a terminal asks every time. The `host-hardening` component ships the file, and
`hosts/lib/tests/host_baselines/test_pi_host_hardening.py` checks it with `visudo`. A malformed
drop-in locks you out of `sudo`.

## Unattended upgrades: two traps

- Use `Origins-Pattern`, not `Allowed-Origins`. apt rewrites the old form to `o=X,a=Y`, which
  matches only a repo that publishes a `Suite:` field. The GitHub CLI repo does not
  (`hosts/tests/host_config/test_unattended_origins_pattern.py`).
- Use the `::` append syntax. A `{ ... }` block reads as a replacement and drops the `-security`
  and ESM pockets.

After a change, verify both `apt-config dump` keys. `Allowed-Origins` must still list `-security`.
`Origins-Pattern` must list the entries of `unattended_upgrades_origins_patterns` in
`hosts/vars.yml`.

## Integrity scans, local mail and the Pi's swap file

The `integrity-scans` (rkhunter), `aide-scan` (AIDE), `accounting` and `host-maintenance`
components run the scans and weekly jobs from systemd timers. [Security Tools](security-tools.md)
says what each scan reports and how to clear it.

- rkhunter runs on every host, Wednesday 02:00. AIDE runs on daniel-box and daniel-server, Monday
  03:00. Both run at `nice -n19 ionice -c3`, on different days so they do not overlap.
- AIDE's first database takes several minutes to build. Expect a long pause, not a hang.
- The timers' push tokens and the Healthchecks.io key arrive as unit credentials, not as files
  under `/etc`.
- The first rkhunter and AIDE baselines stay on the host. `hosts/bootstrap-host.sh` creates them.
- `hosts/bootstrap-host.sh` masks Debian's own `dailyaidecheck.timer`, which would run a second,
  nightly full scan.
- The weekly reboot refuses while `homelab-reconcile` has its validation flag set. It also does
  nothing outside its slot, because a clock correction after a power loss starts its timer.
- The weekly firmware update runs only where `has_fwupd` is true, which is daniel-box.
- AIDE reads only `/usr/lib/homelab/aide.conf`, never Debian's config. It selects only the trees
  the check pages on, so no exclusion list has to name Longhorn, containerd or worktrees.
  `aide --path-check=f:<path>` with that `--config` shows whether a path is in.

How the two scans report:

- Each scan writes a node_exporter textfile, as check `aide-check` or `rkhunter-check`.
  `AideCheckFailed` and `RkhunterScanFailed` read the verdicts.
- `CheckNotReporting` pages when no verdict arrives within 626400s for AIDE or 612000s for
  rkhunter.
- **`aide-check.sh` runs one scan at a time.** It takes `/run/lock/aide-check.lock`, and a run that
  finds the lock held reads DOWN without starting a second scan. So a scan that never finishes
  shows up at the next Monday's run.
- **`rkhunter-check.sh` judges completion from `/var/log/rkhunter.log`, not the exit code.**
  rkhunter exits 1 on a warning and on an error alike.

**No host runs a mail server, and nothing reports by local mail.** The operator ruled this on
2026-12-25. These routes replace mail:

- rkhunter and AIDE report through their textfile verdicts. Debian's own rkhunter crons are off in
  `/etc/default/rkhunter`, and `dailyaidecheck.timer` is masked.
- A failed systemd timer or service fires `SystemdUnitsFailed` on every host.
- Ubuntu's entries under `/etc/cron.*` exit before doing any work on a systemd host, or are
  switched off in `/etc/default`. The exception is `apport`'s daily cleanup of `/var/crash`. A
  failure there shows only as disk use, which `HostDiskFull` and `PiDiskFull` watch.
- A new job goes in a systemd timer, never in a cron, because cron discards a job's output on a
  host with no mail server.

**A fresh install must skip Recommends, or it installs postfix.** rkhunter Recommends a mail
server, and stock postfix listens on every address. `hosts/bootstrap-host.sh` and
`hosts/lib/homelab-updater` both pass `--no-install-recommends`.

**Step 4 of `hosts/bootstrap-host.sh` creates the Pi's swap file,** before its first heavy apt run.
Heavy apt on a 512 MB Zero 2 W runs out of memory without disk swap.

## Loki read-route witness

`/usr/lib/homelab/loki-read-route-health` runs hourly on daniel-box and daniel-server. It checks
that a host process can read logs from `loki-homelab`, and writes that host's
`loki-read-route-health.prom` verdict. `CheckFailed` and `CheckNotReporting` read it per host.
`hosts/components/loki-route-witness/CLAUDE.md` carries the contract. daniel-pi0 is not in the
route's allowed addresses, so it does not run the witness.

The unit is `homelab-loki-route-witness.timer`. After a `down` verdict the script exits 1, and the
service restarts every 15 minutes until the route answers. A slot missed during an outage runs at
boot. To see why it is red:

```bash
systemctl status homelab-loki-route-witness   # shows auto-restart while it is red
journalctl -u homelab-loki-route-witness
```

- **The witness needs the textfile directory group-writable.** It runs as `sys_user`, and the
  kubelet creates the directory as root with mode 0755. The component's tmpfiles.d line holds it at
  root, group `sys_user`, mode 2775.
- **It is a host check because a pod cannot do it.** The read route admits only node addresses, and
  its callers are `probe.py loki-query` and `loki-labels` on a host.
- **Both nodes run it because each arrives from a different address.** A host on the Traefik pod's
  node arrives as that node's `cni0` gateway. A host on the other node arrives as its `flannel.1`
  address. One host's `up` cannot satisfy the other's deadline.
- **The verdict is the response body, never the exit code.** `probe.py` runs curl without `-f`, so
  a refused route returns `404 page not found` with exit 0.
  `hosts/components/loki-route-witness/loki_route_health.py` needs valid JSON, `status: success`
  and non-empty `data`. `hosts/lib/tests/components/test_loki_route_health.py` holds the 404 case.
- `hosts/tests/repo_crons/test_loki_route_witness.py` guards the host list, the deadline and the
  exit code of a down verdict.

## The generated-docs refresh cron, in detail

`homelab-docs-refresh.timer` on daniel-box regenerates the reference pages and rebuilds the site at
06:17 and 18:17. It is a systemd timer, though the repo still calls it the cron. The script is
`hosts/components/docs-refresh/templates/docs-refresh.sh.j2`.

- **The site follows twice a day, and the repo once a week.** Every run serves the pages it
  generated. `save_due` opens a pull request only when the last save on master is a week old. A save
  that fails stays due.
- **The run starts no tests.** CI tests the pull request. A red pull request stays unlanded, so the
  next run reports DOWN and names it. Before the commit the run checks the exit code of the
  generators and the site build, looks for writes outside the two staged paths, and runs the commit
  hooks. A hook that fails publishes nothing.
- **It works in its own worktree, never in the primary checkout.** `prepare_tree` checks out
  `/var/lib/homelab/docs-refresh.d/tree` at the primary checkout's HEAD and runs `git clean -ffdx`,
  keeping only `.venv`. The primary checkout keeps ignored leftovers that CI never sees. The tree
  persists between runs, because the detached landing runs `land.py` from it.
- **A write outside the two staged paths degrades the run.** The commit leaves the write out, the
  next `prepare_tree` discards it, and the run reports DOWN and names it.
- **It keeps one unlanded pull request at a time** (`publish_pr.py unlanded`). It reads origin, not
  the open-PR list. It closes a previous pull request that conflicts with master and deletes its
  branch.
- **Each failing run keeps its own log** in `/var/lib/homelab/docs-refresh.d`, named
  `failure-<UTC start>.log`. The script keeps the newest five.
- **A command's output goes into the `status=` message as one line.** The journal splits a record
  at each newline.
- **Check a third staged path, or a new hook on either path, against generator output.** A hook
  that can fail on that output stops every run. Vale is the one kept exception: it lints
  `docs/assets/generated/fragments/`, and a Vale error there reports DOWN until someone fixes the
  generator.
- **`PUSH_STATUS` defaults to `down`,** so a code path that forgets to set it reports a failure.

## The journald cap, the rsyslog filter, and what a forensic read loses

Two files work as one setting, and deploying either alone is a defect:

- `50-homelab.conf` caps the journal (`SystemMaxUse=1G`, `MaxLevelStore=notice`) and sets
  `MaxLevelSyslog=info`.
- `/etc/rsyslog.d/49-homelab-info-filter.conf` then drops info and debug for every facility that
  reaches rsyslog through journald.

The two levels differ so that the SSH authentication trail survives. `Accepted publickey ...
SHA256:` and every `pam_unix(...:session)` line are priority info, and nothing else records which
key logged in. rsyslog sees only what journald forwards.

**The filter exempts three facilities.** `auth` and `authpriv` carry the authentication records.
`kern` must be exempt because rsyslog reads kernel messages itself through `imklog`, so dropping
their info would remove lines from `kern.log`. The filter also drops the kernel's martian-source
lines between two pod addresses.

The `rsyslog-filter` component ships the filter to each host whose `has_rsyslog` is true.
`homelab-reconcile` runs `rsyslogd -N1` before it restarts rsyslog, so a broken file holds the
host. AppArmor confines `rsyslogd` to `/etc/rsyslog.conf` and `/etc/rsyslog.d/**`, so checking a
candidate in a temporary directory fails. The profile attaches by path, so a copy of the binary in
that directory parses the candidate unconfined.

**Remote Control's status redraw never reaches the journal.** `claude rc` redraws a six-line block
every second, on the same output stream as its session events, and has no quiet flag. The unit runs
it under `hosts/components/claude-code/files/claude-rc-drop-redraw.sh`, which drops the redraw
lines by their text and keeps the events. A journald rate limit would count both against one
budget.

### Reading a boot despite the cap

- Info lines are not in the journal, or in `/var/log/syslog` except for `kern`, `auth` and
  `authpriv`. That includes k3s's output, every `Starting` and `Started` unit line, and timesyncd's
  `Initial clock synchronization` step.
- So an empty `journalctl -u k3s` window means nothing at notice or above, not that nothing
  happened. For k3s, read `/var/log/k3s.log`
  ([why](k3s-node-plane-crons-and-incidents.md)).
- Kernel info lines survive in `/var/log/syslog` only: `NIC Link is Up`, veth and `cni0` bridge
  events, `PM: suspend entry`. **Grep syslog before you conclude that nothing happened.**
- **Check the clock.** daniel-box's hardware clock is dead. A boot with no network runs on the
  previous shutdown's time until the first NTP step, and that step is an info line nobody stores.
  To find the step, compare `__MONOTONIC_TIMESTAMP` with `__REALTIME_TIMESTAMP` in the journal. A
  jump in their difference is the step, and every wall time before it is early by that amount.
- **The step starts each calendar timer whose slot lies in the gap.** `hosts/lib/timer_slot.py`
  stops the weekly reboot, the firmware update, the autoremove and daniel-pi0's kernel install from
  running then.
- **daniel-pi5's hardware clock has no battery, and it runs `chrony`.** Its package starts
  `chronyd` with `-s`, which restores the drift file's time at boot
  (`hosts/daniel-pi5/units/chrony-dropin.conf`). The step after a power loss is then the outage
  plus up to about an hour.

## The iGPU gate

The `host-hardening` component ships `/etc/modprobe.d/i915.conf` (`options i915 enable_guc=2`)
where `has_igpu` is true. It takes effect only after `update-initramfs -u` and a reboot. The
rebuild procedure in [Host Packages](../deploy/host-packages.md) runs both by hand.

`has_igpu` means the host passes `/dev/dri` to Jellyfin. That works for AMD too, but `enable_guc`
is Intel-only. A future AMD or NVIDIA host with `has_igpu: true` needs its own flag before it
installs this file.

## Why it works this way

- **2026-08.** `MaxLevelSyslog=notice` ran for four weeks and deleted the SSH authentication trail.
  sshd's `LogLevel VERBOSE` was correct throughout: it bounds what sshd writes, not what survives.
- **2026-08-17.** A drift check reported daniel-server healthy while its checkout was 39 commits
  behind, because it compared a stale checkout with itself. It had also passed a hand run as
  `ubuntu` but failed as root. Test a host check as the user it runs as.
  `GIT_TEST_ASSUME_DIFFERENT_OWNER=1` reproduces git's refusal of another user's checkout.
- **2026-10-19.** An AIDE scan on daniel-box was still running after 35 hours. The one-scan lock
  came from it.
- **2026-11-12.** A whole-root AIDE scan outgrew the Pi's 456 MB, and the watchdog reset the board
  twice. daniel-pi0 runs no AIDE.
- **2026-12-10.** Remote Control's redraw was 93% of daniel-box's syslog volume.
- **2026-12-23.** The docs refresh stopped running the test suite before its commit. CI tests the
  same pull request, and one run used 57 minutes of processor time.

## See also

- [Raspberry Pi Tuning](pi-host-tuning-record.md): the Pi's own tuning, including
  `has_rsyslog: false`, which keeps the `rsyslog-filter` component off the Pi.
