# Host Packages

The host-package pipeline builds `homelab-*` Debian packages from master on daniel-box, signs
them, and serves them as an apt repository at `http://<daniel-box server_ip>:8791`. The
`builder` component of `homelab-daniel-box` installs the builder half on daniel-box; its
rules and its design are in `hosts/components/builder/CLAUDE.md`.

This page holds the procedures an operator runs when the pipeline stops or must be stopped:

- the two host-plane pages, and clearing a host's hold with either lever;
- the three stop levers: a host's timer, the builder hold, and the disarm;
- rolling a host back;
- rotating the archive key, or recovering from a revoked one;
- rebuilding a cluster node, adding a host, and upgrading a host's Ubuntu release;
- the signer's pages, and the five builder pages.

## How a package reaches a host

1. `homelab-builder.timer` runs `homelab-builder.service` every 2 minutes. The builder fetches
   master, picks the newest green first-parent commit since the last one it built, renders and
   builds every package whose render changed, and writes them to
   `/var/lib/homelab-builder/staged/` with `staged/chosen`, which names that commit.
2. Every builder run that exits 0 starts `homelab-repo-sign.service` through `OnSuccess=`. The
   signer checks every staged entry, copies the packages into
   `/var/lib/homelab-signer/repo/pool/main/`, and regenerates and signs the indexes. The
   signed `Release` carries `Valid-Until` seven days after its `Date`, and the signer re-signs
   the unchanged tree once its `Date` is 24 hours old.
3. `homelab-apt-repo.service` serves `/var/lib/homelab-signer/repo/` on port 8791. Each host's
   `homelab-updater-poll.timer` asks it for a changed index, every minute on daniel-box,
   daniel-server and daniel-pi5 and every 15 minutes on daniel-pi0, and starts
   `homelab-updater.service` once per new version of a package the host installs
   (`hosts/components/updater-poll/`). The updater installs the newest versions and runs
   reconcile.
4. `homelab-updater.timer` starts the same service on its own schedule, every 5 minutes on
   daniel-box, daniel-server and daniel-pi5 and once a day on daniel-pi0. It is the fallback for a
   poll that did not start the updater, and it retries an updater run that failed.

The builder's state is `/var/lib/homelab-builder/state.json`. Its `last_built` key names the
commit it last built. `/var/lib/homelab-builder/published/` holds the render of each package as
it was last staged. The signer's state is `/var/lib/homelab-signer/state.json`, and a refused
set lands in `/var/lib/homelab-signer/refused/<UTC time>/`. Both services log to the journal:
`journalctl -u homelab-builder -u homelab-repo-sign`.

## The host packages

Each host installs `homelab-updater` and its own package, which `hosts/<host>/package.yml`
lists.

- `homelab-daniel-pi0` ships reconcile, the secrets unit and the Pi's heartbeats. It depends on
  `homelab-tools`, whose `arm64` build ships only `sops` and `node-exporter`: `tools_on` in
  `hosts/packages/homelab-tools/package.yml` holds that build to the tools the Pi's packages
  name.
- `homelab-daniel-server` ships reconcile, the secrets unit, the
  UPS shutdown chain and the `k3s-gates` component, whose `/usr/lib/homelab/k3s_gates.py` the
  k3s-agent Plan's `prepare` runs. It also ships the k3s agent's whole host
  half (`hosts/components/k3s-agent/`) and the hypervisor with its monthly etcd restore drill
  (`hosts/components/hypervisor/`). The `k3s-agent` component also writes the read-only
  `~/.kube/config` there, from `k3s_readonly_token` and the CA the agent fetched at its
  join, so `kubectl`, `probe.py` and a landing read the cluster from a session on that node.
- `homelab-daniel-box` ships reconcile, the secrets unit and the
  `k3s-restart` component, with the `k3s-gates` component that ships the script the restart
  imports. Its one credential is `k3s_readonly_token`. The package owns files that `k3s.service`'s
  `ExecStart` names, and removing it deletes them.
  daniel-server's package leaves `k3s-restart` off, so a k3s-agent restart there stays a
  hand step.
- `homelab-daniel-pi5` ships reconcile, the secrets unit, the k3s agent's host half
  (`hosts/components/k3s-agent/`) and its own node exporter
  (`hosts/components/pi-node-exporter/`). It ships no `k3s-gates`, so the operator
  [upgrades its k3s by hand](../recovery/upgrades/k3s-upgrade.md#upgrade-daniel-pi5-by-hand).

## The restart contract

`homelab-reconcile` is the only process that starts or restarts a unit outside the boot path,
unless the manifest marks the unit `windowed`. `homelab-secrets` calls no `systemctl`, and
systemd's own `Restart=` policy and an operator's hand command stay outside the rule.

- **Hand path.** `systemctl start homelab-reconcile` runs one reconcile now. A person who
  restarts `homelab-secrets` by hand restarts no dependent: that run queues the dependents of
  every changed output in `/run/homelab-secrets/pending.json`, and the next reconcile run
  restarts them.
- **`windowed` units.** Reconcile neither starts nor restarts a unit the manifest marks
  `windowed` (`k3s.service` and `k3s-agent.service`). Its queue entry is
  dropped. Two other processes restart such a unit, each under its own condition:
    - **SUC's upgrade container** restarts it after replacing the binary. It runs when `promote`
      applies a changed Plan, behind the Plan's `prepare` gates, outside any window.
    - **`homelab-k3s-restart.service`** (the `k3s-restart` component) restarts it inside
      the host's `k3s_restart_window`, once per changed hash of the files the package ships for
      the unit. It runs behind `k3s_gates.py host` and makes one attempt per hash. A package
      that lists the component declares the credential `k3s_readonly_token`.
    - **The two exclude each other on a node.** `prepare` refuses while
      `/run/homelab-k3s-restart/` exists, which the unit's `RuntimeDirectory=` creates. The unit
      refuses while a Plan is applying or a SUC Job in `system-upgrade` has no `Complete` or
      `Failed` condition.
    - **To pause the window**, run `sudo systemctl mask --now homelab-k3s-restart.timer`. To
      resume, `unmask` it and `start` it. **To retry a failed attempt**, remove
      `/var/lib/homelab-k3s-restart/failed.sha256`. A k3s that a failed restart left down is
      restarted by hand, because the unit's gates need the API.
      `docs/recovery/break-glass.md`, *Scenario: `systemctl restart k3s` never returns after an
      API-server flag change*, has the steps.
- **The restart set.** Before step 2, reconcile builds one set from the units whose file or
  drop-in changed and the units in `pending.json`. A unit enters it only when it is enabled or
  active. Step 2 starts every other enabled unit that is not active. Step 3 restarts the set.
  Each unit gets at most one call per run, preceded by `systemctl reset-failed`, and no call
  uses `--no-block`.
- **A changed socket.** systemd refuses to start a socket while its service runs. Reconcile
  therefore stops the running service of the same name, restarts the socket, and starts the
  service again.
- **A unit the package drops.** Step 1 stops a dropped `homelab-*` unit. A template such as
  `homelab-rootq@.service` gets no call of its own, because systemd refuses one. Reconcile stops
  its loaded instances instead, once their file has gone. A dropped unit without the `homelab-`
  prefix is stopped only when it is active and its `LoadState` is `not-found`, such as `deploy-ui`
  on a host whose package drops it. In any other load state another package still ships the unit
  and it lost only the homelab drop-in, so reconcile restarts it under the restart set's rule.
- **A unit that cannot start yet.** A unit whose rendered outputs do not exist, or whose call
  fails, is added to `pending.json` and keeps its old hash in `applied.json`. The run exits 1,
  so the host holds. The next run tries it again.
- **A package that ships `secrets-unit`.** The package holds each `secrets/values/` file whose
  name the host's tree names (`secret-rotation.md`, *How a secret is stored*). The manifest then carries `secrets_inputs_sha256`. When it differs from
  `applied.json`, or `homelab-secrets.service` is not active, reconcile runs a blocking
  `systemctl restart homelab-secrets.service` before step 2. Legacy entries retire only once
  that unit is active and every credential and output in `secrets.json` exists. A package
  without the field makes no call that names `homelab-secrets`, as the Pi's once did.
- **A legacy entry whose replacement failed to start.** Reconcile keeps the entry while a unit
  the same component or package spec ships failed to start in that run, and logs
  `keeping <entry>: <unit> failed to start`. The failed start already fails the run, so the host
  holds, and the entry retires on the first run after the unit starts. A held host runs no
  reconcile until a newer host package or `--clear-hold`. A unit reconcile did not try to start blocks nothing: a
  `manual`, `windowed` or masked one.
- **The overlap while a host holds.** The keep is per spec, so old and new schedulers can both run
  until the hold clears. A failed timer keeps every cron of its spec, including one whose own timer
  started: a failed `homelab-apt-autoremove.timer` keeps `Weekly system restart` beside a running
  `homelab-reboot.timer`. A kept cron also overlaps its own timer once that timer starts outside
  reconcile, by hand or at boot. The trade favours a job that runs twice over one that does not
  run, and the hold pages the operator.
- **A legacy directory.** A `path` entry naming a directory retires only once the directory is
  empty: reconcile runs `rmdir`, never a recursive delete. A non-empty one stays and fails the
  run. A package therefore lists the directory after the files in it, as the Pi's does for
  `/etc/homelab/interim`.
- **A scratch or cache directory.** A directory entry is only for a directory whose every file the
  package can name. A unit's scratch or cache directory fails that rule, because the unit writes
  files with unpredictable names into it. Step 1 stops a dropped unit mid-run, so its scratch tree
  stays behind, and an `rmdir` in step 4 would fail the run and hold the host. The package lists
  only the files with fixed names, such as a lock file, and leaves the directory out. The operator
  removes the directory by hand if it matters. `hosts/tests/host_config/test_legacy_cache_directories.py`
  refuses a `legacy:` path that is `/var/cache` or any `.cache` directory, such as
  `/var/lib/claude/.cache` in the agent user's home, or a directory directly inside one.
- **No legacy unit.** A legacy entry is a `path` or a `cron`. Under `/etc/systemd/system` the
  render accepts only a drop-in: a `<unit>.d/<name>.conf` file or its `<unit>.d` directory,
  listed after its files. Reconcile retires those in step 1d, before it builds the restart set.
  It removes them, runs `daemon-reload`, and restarts the unit each one shadowed under the unit's
  own policy. After a failed reload they stay on the list to retire, and the run fails. The
  render refuses a unit file there, because reconcile has no hand-off that replaces a whole
  unit. Renaming a unit that holds a port, or retiring an `/etc` copy of a unit, needs that
  hand-off added to reconcile first. `dpkg` removes a package's own files.
- **A legacy path a package owns.** Reconcile never removes a path that `dpkg -S` names an
  owner for. An owner that lists the path as an `obsolete` conffile does not count, because
  `dpkg` never writes that file again. A release upgrade leaves such a file when it moves a
  conffile to another package: 26.04 moved `/etc/logrotate.d/cloud-init` to `cloud-init-base`,
  and the `host-maintenance` component's legacy entry removes the leftover.
- **The entry's state follows the owner's kind.** A path a package ships as a plain file
  retires the entry, because `dpkg` removes that file itself once the package drops it. A path
  a package ships as a live conffile keeps the entry pending without failing the run, so a
  host that runs the package before its release upgrade still removes the leftover after it.
  A failed `dpkg-query` keeps the entry and fails the run, like a failed `dpkg -S`.
  `ownership()` in `hosts/lib/homelab-reconcile` decides it, and
  `hosts/lib/tests/reconcile/test_homelab_reconcile.py::test_a_live_conffile_waits_unretired_and_goes_once_an_upgrade_makes_it_obsolete`
  holds it.
- **A toggle-gated legacy entry.** A `legacy:` entry may carry `when:`, and ships only while it
  holds. The claude-code component uses it to remove the textfile metrics a disarmed timer
  wrote: the toggle that drops the timer adds the entry. Step 1 stops the dropped timer and service before step 4
  removes the file, so a run in flight cannot write it back. Reconcile rebuilds its retired set
  from each manifest, so an entry that drops out when the timer is re-armed retires its path
  again on the next disarm.

## Activation, pending state and drift

`dpkg` installs a packaged file and applies nothing. A file entry in a `component.yml` therefore
carries `activate:`, and reconcile runs that action in step 3b when the installed file's hash
changes. The grammar and the validations are the docstring of
`hosts/lib/reconcile_lib/activate.py`.

- **A validation failure is a fault.** `sshd -t` or `rsyslogd -N1` fails, or reconcile
  cannot parse a sysctl or journald file. The running service stays as it was, the run exits 1,
  the host holds, and reconcile writes `/run/homelab/validate-failed`. The next run that passes
  every validation removes the flag. `homelab-reboot.timer` refuses to reboot
  while the flag exists.
- **Reboot-pending and activation-pending.** A `reboot` action creates
  `/run/homelab/reboot-pending`, which the next boot clears. A `manual:<unit>` action, or any
  action on a unit the manifest marks `manual` or `windowed`, records the unit's `InvocationID`
  in `applied.json`. The record clears when the unit restarts. Reconcile writes both states to
  `homelab_host_reboot_pending{host}` and `homelab_host_activation_pending{host,unit}` in
  `homelab_host_reconcile.prom`, beside the updater's `homelab_host.prom`. While the flag
  exists, `homelab_host_reboot_pending_since_seconds{host}` carries its mtime, the time the
  host first owed the reboot; a later reboot-class change leaves it alone. The updater runs
  reconcile only when a package changes, so `homelab-reconcile-metrics.service` runs
  `homelab-reconcile --metrics` once per boot. It rewrites the file from `applied.json`, and
  the reboot-pending series reads 0 after the reboot that cleared the flag.
  `HostRebootOverdue` pages a flag older than 8 days, which means the weekly reboot did not
  run or was refused: read `journalctl -t weekly-restart` on the host, then reboot it.
- **Start times.** Each time reconcile starts or restarts a unit in steps 2 or 3, it
  records the time of the call and writes it as
  `homelab_host_unit_started_seconds{host,unit}`.
- **Drift is not a failure.** `homelab_host_reconcile_drift{host,arm}` counts items an arm
  left alone on purpose: UFW rules the floor kept, libvirt objects a running guest still
  references, and users the floor kept.
  The run succeeds, so a revert still updates the host. The `host_packages` check names a
  non-zero count in its message and does not go down. To retry the items before the host's next
  package version, run `sudo systemctl start homelab-reconcile.service` on the host
  (**operator-only**).

## The UFW arm

A host package declares firewall rules in a `ufw:` key, and the UFW arm of reconcile
(`hosts/lib/reconcile_lib/ufw.py`) keeps them. The arm labels every rule it writes with
`comment 'homelab:<id>'`, or `homelab:keep:<id>` for the SSH and join rules it must never
delete. A manifest that declares no UFW rule, and has never declared one, makes the arm run no
`ufw` command at all.

UFW 0.36.2-6, measured on Ubuntu 24.04 by extracting the package and driving its Python front
end with `--rootdir` on a copy of the stock `/etc/ufw`:

| Command | Result |
|---|---|
| `ufw allow 80/tcp comment 'x'`, then `ufw allow 80/tcp comment 'y'` | one rule, comment `y`: appending an existing spec relabels it in place |
| `ufw insert 1 allow 8/tcp comment 'b2'` for a spec that exists | `Skipping inserting existing rule`; the old comment stays |
| `ufw delete allow 80/tcp` | deletes the rule whatever its comment |
| `ufw delete allow 22/tcp comment 'zzz'` | `Could not delete non-existent rule`; a different comment matches nothing |
| `ufw show added` | `ufw <spec> comment '<text>'` per rule, in order, and `(None)` for an empty list |

The measurement did not cover exit codes, and it did not cover the `Status: inactive` output of
`ufw status numbered`, which needs root and iptables. The container case that records both is an
open follow-up. The stub in `hosts/lib/tests/_reconcile_stub.py` replays the table above.

So the arm adopts a rule that predates it, such as the live hosts' `limit 22/tcp` with no comment, by
appending it again, and it uses `insert 1` only for a spec that is missing. A legacy entry that
names a spec a declaration shares never deletes it, because that rule is the adopted one.

A rule may carry `when:`, and ships only while it holds. The k3s join rules for a node's WiFi
address use it, because a node may declare none.

**To change a rule, edit its `spec` and keep its `id`.** The arm adds the new rule first, and it
deletes the old one only after `ufw show added` lists every declared rule in the right order. A
`keep` rule is the exception, so that no edit can cut off SSH. The arm adds the new rule beside the
old one, counts the old one as drift and names it in the journal. Delete the old one at the host's
console with `sudo ufw delete <spec>` (**operator-only**).

Reconcile enables UFW only when `ufw status` reads `Status: inactive`, and only once the keep
rules `ssh-limit` and `lan-ssh` are declared and present. A rebuilt host is the case it exists
for. The live hosts are active, so there the step does nothing.

### A default policy is set only when it differs

On an active firewall, `ufw default <policy> <direction>` stops and starts the whole ruleset,
even when the policy is unchanged. `frontend.py` `set_default_policy` calls `stop_firewall()`
and then `start_firewall()`, and `ufw enable` on an active firewall calls `start_firewall()`
too. The start flushes every UFW chain before it reloads them from `/etc/ufw`. On a k3s node,
kube-router's network-policy sync saves the filter table and restores all of it. A restore of
a snapshot taken inside that window writes the flushed chains back.

That happened on daniel-box on 2026-10-25. The first install of a package whose `builder`
component declares `ufw:` ran the arm, which then issued two `ufw default` calls. kube-router
logged a sync at 14:14:43.722, and the first `[UFW BLOCK] IN=lo` came at 14:14:43.8.
`ufw-before-input` was left holding only `-j ufw-user-input`, which is the last line
`ufw_start` appends. Loopback traffic was dropped, so host DNS on 127.0.0.1 and k3s's own API
failed. k3s lost its lease and exited at 14:14:54. `/etc/ufw/before.rules` was intact
throughout, and a manual `ufw reload` at about 14:28 restored the chain.

So the arm reads `ufw status verbose` and sets only a policy that differs. A steady-state run
issues no command that reloads the firewall. An inactive UFW prints no policies, so there the
arm sets both, which reloads nothing. Last, on an active UFW, the arm reads
`iptables -S ufw-before-input`. When the chain lacks `-A ufw-before-input -i lo -j ACCEPT`,
the run fails, and the failure holds the host. The check only reads and restarts nothing. The
repair is an operator's `ufw reload`, which opens the same window again. The check reads once,
straight after the arm's commands, so it misses a restore that lands later. The arm owns
the enable on every host.

A rule add, relabel or delete on an active firewall still reloads the user chains. Those
chains sit below the before chains, so loopback and established traffic survive that window.

## The users, libvirt and line arms

Three more arms of reconcile keep state that `dpkg` does not hold. Each has the same early exit
as the UFW arm: a manifest that declares nothing for the arm, and has never declared anything,
makes the arm run no command at all. The keys a component writes are the docstring of
`scripts/renderer/renderer_lib/host_arms.py`, and each arm's manifest schema is the docstring of
its module in `hosts/lib/reconcile_lib/`.

| Arm | A component declares | The arm keeps | A fault holds the host | Drift never holds it |
|---|---|---|---|---|
| `users` | `users:` with a fixed uid per user | the users, created by `systemd-sysusers` from `/usr/lib/sysusers.d/homelab.conf` | a declared uid that differs from the live uid, a user still missing after `systemd-sysusers` | a user the floor kept |
| `libvirt` | `libvirt:` with networks and network filters, each XML pinning its name and UUID | the objects, defined when their XML hash changes or libvirt lost them | a failed define | a removal that libvirt refuses |
| `lines` | `lines:` with line or block edits and an optional `activate:` | one anchored line or one marker-delimited block per edit | an edit of an owned file that is not a conffile | none |

Reconcile runs the users arm before `homelab-secrets`, so an output can belong to a user or
group the same package version adds. It runs the line arm next, before it starts any unit, so the
activation step reads the file the line arm edited. It runs
the libvirt arm and then the UFW arm last. The line arm therefore edits `/etc/ufw/sysctl.conf`
before an enable of UFW applies it.

- **To change a file another package owns, use the first of these that fits:** a drop-in directory
  the program reads; the line arm, for a conffile or a file no package owns; a homelab copy that a
  unit drop-in names. Never ship the owned path, because `dpkg` then refuses the unpack and every
  later update stops. Never divert it ([Each Host Has Its Own Package](../adr/0029-each-host-is-configured-by-its-own-package-not-ansible.md)).
- **The arms delete nothing they did not record.** The users arm expires a user that leaves the
  list with `usermod --expiredate 1` and never deletes one, and clears the date when a later
  list declares the user again. The libvirt arm removes only a name
  its own record holds, so libvirt's `default` network is never touched. The line arm never
  removes a line. Removing a user's home, or a line, is an operator step.
- **An empty declaration is a floor.** A revert to a version that declares no users, or no
  libvirt object, expires and removes nothing, and counts each recorded item as drift. Without
  that floor a revert would remove the agent users or the staging network, and a host held
  after a revert could never clear its hold.
- **The line arm refuses an owned file unless it is a conffile.** It runs `dpkg -S` and then
  `dpkg-query -W -f='${Conffiles}'` on each owner. An unowned file, and a conffile, take the
  edit. Any other owned file is a fault: the package shipped something wrong. The arm
  rewrites a file in place and keeps its owner and mode, because sshd rejects an
  `authorized_keys` file with the wrong ones. Its regexp and markers equal the Ansible-era
  task's, so the first run adopts the line or block that task wrote.
- **The checks at render time run before the arm's.** A `lines:` entry whose line its own regexp
  misses would be appended again on every run, and a libvirt XML without a `<uuid>` would make
  `net-define` collide with the live object. Both fail the render.

The line arm's two owning-package upgrade cases run on both sides. The tests in
`hosts/lib/tests/reconcile/test_reconcile_lines_arm.py` cover the arm's side with stub `dpkg`. The
`host_packages` container job covers the `dpkg` side (`scripts/validate/validate_lib/conffile_case.py`).
It installs a fixture package that owns a conffile, then a homelab fixture whose `lines:` edit lands
in it, and upgrades the owner under `--force-confold`: once with the conffile unchanged and once
changed. Each upgrade records whether `dpkg` kept the local file or held the package back. The
case fails when the line was gone before the next reconcile, and checks it again after that
reconcile.

### Getting a host out of one of these holds

A fault in these arms holds the host like any failed reconcile. The updater then installs only a
newer host package, once per version, until one reconciles.
`hosts/lib/tests/reconcile/test_reconcile_hold_way_out.py` drives the real
updater against the real reconcile through a uid mismatch. It proves that `--clear-hold` alone
keeps the hold while the fault stands, and that a version which declares the live uid
clears it, on a timer run and by hand. The commands are the ones in *Clearing a host's hold* (**operator-only**).

## The `udev` arm

Step 5 of reconcile reloads `udev` when a package's rule changes. A package ships a rule as
`/usr/lib/udev/rules.d/NN-homelab-*.rules`. Reconcile hashes each such file and compares it with
`udev` in `applied.json`. A rule that is new or whose hash differs runs
`udevadm control --reload-rules` and then `udevadm trigger --subsystem-match=usb`. A host with no
such rule, an unchanged rule and a dropped rule make no `udevadm` call. After a drop, a device
keeps the mode of its last `udev` event until the next event, such as a re-plug, a trigger or a
reboot. A failed call exits 1 and leaves the old hash, so the next run retries it.

## Host-plane pages

Three Alertmanager rules in observability's `host-checks` group page on a host's updater. Each
carries the host's name as `service`, and the alert's description names what to read first.
The first two carry `severity="critical"`. The third carries `severity="warning"`.

- **`HostReconcileFailed`** fires when `homelab_host_reconcile_ok` has read 0 on a host for 15
  minutes. The updater writes 0 on every run while the host holds after a failed reconcile,
  so the alert stands through each newer version that fails too. Read `journalctl -u
  homelab-updater -u homelab-reconcile` on the host and fix the cause. When the fix is a newer
  host package, merging it is enough (*Clearing a host's hold*). Otherwise clear the hold
  with one of the updater's two levers, run as root on the host:
    - `/usr/lib/homelab/homelab-updater --clear-hold` reruns reconcile against the installed
      packages and clears the hold if it passes;
    - `/usr/lib/homelab/homelab-updater --clear-hold --install-newest` clears the hold, then
      installs the newest packages and reconciles as a timer run does. Use it when the fix is
      a newer package.
- **`HostUpdateStale`** fires when a host listed in
  `k8s/roles/observability/defaults/main.yml:observability_expected_hosts` reports no
  successful update within its `limit_seconds`. It also fires when the host's exporter is up
  and serves no success timestamp. Either must last 5 minutes. A failed fetch writes no metric, so an unreachable
  repository, a stopped `homelab-apt-repo.service`, a firewall rule, a keyring mismatch and a
  stopped timer all end here. Read `systemctl status homelab-updater.timer` and `journalctl -u
  homelab-updater` on the host. A dead exporter does not fire it: that host's `up` at 0 keeps
  the rule quiet.

Each limit exceeds the longest gap between two of the host's updater fires plus the updater's
`TimeoutStartSec`, so one failed fetch never pages.
`scripts/renderer/tests/host/test_renderer_host_update_limits.py` fails a limit the host's rendered
schedule outgrows.

## Clearing a host's hold

A failed reconcile makes a host's updater write `/var/lib/homelab-updater/hold`, and
`HostReconcileFailed` pages 15 minutes later. The hold stops the updater only. No setup apply
upgrades a host's packages, but a hand `apt upgrade` still can. Each lever runs
as root on the held host, from a LAN session:

1. Read `journalctl -u homelab-updater -u homelab-reconcile` and fix the cause. Reconcile logs
   `<action> starts` and `<action> took <N>s` around every command it calls. A run its start
   timeout killed ends on the `starts` line of the action it was in, when the time ran out inside
   a command or the `dpkg` lock wait. Python work between commands has no line, so a long gap after
   a `took` line means that work. The wait for the apt transaction, post-invoke hooks included, runs
   first in `homelab-reconcile-wait.service` under its own 5-minute limit, and logs `wait for apt
   to release the dpkg lock took <N>s` with the same tag.
1. When the installed package is fine and the failure was transient, rerun reconcile. The
   command clears the hold only if reconcile passes:

    ```bash
    sudo /usr/lib/homelab/homelab-updater --clear-hold
    ```

1. When the installed package itself makes reconcile fail, merge the fix or the revert. The held
   host installs it by itself once the builder publishes it (*What a held host still installs*).
   To install it at once, or when the fix is only in a shared package such as `homelab-tools`,
   clear the hold and install the newest versions:

    ```bash
    sudo /usr/lib/homelab/homelab-updater --clear-hold --install-newest
    ```

    A failure writes the hold again. With nothing newer published, this acts as
    `--clear-hold`.

### What a held host still installs

The hold names the updater and the host package that failed. A timer run on a held host installs
a published host package newer than the one the hold names, with the newest shared packages beside
it, and runs reconcile. The fetch is the one every run makes, so an index apt cannot verify
installs nothing.

- **Each version is tried once.** The updater writes the newer version into the hold before it
  touches `dpkg`. A version that fails to install, fails reconcile or is cut off is never retried.
  The hold never moves to a lower version, so a hand downgrade does not bring a failed version back.
- **A second failure keeps the hold.** `HostReconcileFailed` goes on firing, and the updater logs
  `<package> <version> did not reconcile either, after <version> failed`.
- **A newer shared package alone does not end the hold,** because reconcile would run again on the
  host package that failed. Nor does the updater go past the hold while `dpkg --audit` lists an
  interrupted install. Both wait for `--clear-hold --install-newest`.
- **To stop a host on purpose, mask its timer** (*Stopping updates on one host*). Neither the timer
  nor the poll starts the updater then. A hold file whose content is not exactly the updater's own
  two lines also stays until `--clear-hold`.

The updater reads no other stop. `DEPLOY_HOLD` holds `promote` and never held a host package.
`scripts/validate/validate_lib/hold_case.py` runs the whole path against real apt and systemd.

## The timers the Pi package ships

`homelab-daniel-pi0` links these timers in `timers.target`:

- `homelab-updater.timer` installs the newest packages and runs reconcile;
- `homelab-updater-poll.timer` (`hosts/components/updater-poll/`) starts that same updater within
  about 15 minutes of a publish;
- `homelab-pi-sd-health.timer`, `homelab-pi-gz-integrity.timer`,
  `homelab-pi-watchdog-health.timer` and `homelab-pi-audit-health.timer` run the heartbeats of
  `hosts/components/pi-heartbeats/`, which also ships `homelab-pi-watchdog-log.service`;
- `homelab-crowdsec-probe.timer` (`hosts/components/crowdsec-probe/`) runs CrowdSec's edge
  probe once a minute, as the same user as the heartbeats;
- `homelab-pi-power-wake.timer` (`hosts/components/pi-power-wake/`) looks once a minute for mains
  coming back after an outage, and wakes the k3s nodes that the outage took down;
- `homelab-pi-wireguard-check.timer` (`hosts/components/pi-wireguard/`) compares the backup VPN
  with its config every 5 minutes.

To confirm the package owns the probe and its last run succeeded, run this read-only call:

```bash
ssh daniel-pi0 'dpkg -S /usr/lib/systemd/system/homelab-crowdsec-probe.timer; systemctl show homelab-crowdsec-probe.service -p ExecMainExitTimestamp -p ExecMainStatus -p Result -p User; stat -c "%U %n" /var/log/pi-health'
```

To stop the probe for a while, run `sudo systemctl stop homelab-crowdsec-probe.timer` on the Pi.
The next package install starts it again. To stop it for good, drop the timer's `enable:` line
from the component in a package version. Reconcile stops the timer on the install that drops it.

## Stopping updates on one host

To stop one host installing anything, mask its updater timer on that host:

```bash
sudo systemctl mask --now homelab-updater.timer
```

The mask stops both routes to an install: `homelab-updater-poll.timer` keeps running, but it
starts no updater while `homelab-updater.timer` is masked. `systemctl stop` alone does not hold
it back.

Reconcile never starts or restarts a masked unit, so no later package undoes the mask.
`HostUpdateStale` fires for the host once its limit passes, which is expected. To resume:

```bash
sudo systemctl unmask homelab-updater.timer
sudo systemctl start homelab-updater.timer
```

## Stopping every publish: the builder hold

To stop the pipeline publishing anything to any host, create the hold on daniel-box:

```bash
sudo touch /etc/homelab-builder/hold
```

`sudo touch` makes the file root's, and neither service user can remove it. While it exists:

- the builder fetches and builds nothing. Its unbuilt-since series reads `reason="hold"`, so
  the metric still shows how far master has moved past the builder;
- the signer leaves `staged/` as it is and publishes nothing new. It still re-signs the
  published tree once its `Date` is 24 hours old, so a long hold never lets `Valid-Until`
  lapse on every host.

To confirm the hold took, read `journalctl -u homelab-repo-sign -n 5`. The newest run logs
`held by /etc/homelab-builder/hold`. To release the hold:

```bash
sudo rm /etc/homelab-builder/hold
```

The next builder run builds the newest green commit and stages again any set the hold kept.
The signer then publishes it. `HostPackageBuilderStalled` pages once a hold has left a
commit waiting to be built for 7200 seconds.

To stop the pipeline for longer than an incident, pause the timer instead. Run
`sudo systemctl mask --now homelab-builder.timer`, and `sudo systemctl unmask homelab-builder.timer
&& sudo systemctl start homelab-builder.timer` to resume. The repository keeps serving the last
published tree while the timer is paused, and `HostUpdateStale` fires once a host's limit passes
with nothing new. To take the repository down too, stop `homelab-apt-repo.service`; each host's
updater then fails its fetch.

## Releasing the other hosts before the canary reports: the rollout gate

daniel-server is the only canary. A run that changes daniel-server's package and at least one
other host's stages daniel-server's alone and opens a gate at that commit. While the gate is
open, the unbuilt-since series reads `reason="canary"`, and its `sha` names the gate's commit.
The gate closes by itself once Prometheus reports daniel-server at that commit or a descendant
with `homelab_host_reconcile_ok` at 1, and the next run stages every deferred package together.
A run that leaves daniel-server's package unchanged opens no gate.

The Pi is never a canary: the operator ruled on 2026-11-12 that the Pi gets no work daniel-box
or daniel-server could do, after a Pi canary held daniel-box's package a median 18 minutes and
up to 8 hours. daniel-box runs the builder and the signer, so it is never a canary either.
`NEVER_CANARY` in `hosts/lib/builder_rollout_gate.py` names these two hosts and daniel-pi5. A
gate whose host is not in `CANARY_ORDER`, such as one an older builder opened, closes on the
builder's next run. `HostPackageBuilderStalled` pages once a gate has stayed open for 7200
seconds, like every other reason.

To close the gate before the canary reports, name the gate's commit on daniel-box. The gate's
commit is the `sha` label of the series, and a descendant of it also works:

```bash
echo <sha-from-the-canary-series> | sudo tee /etc/homelab-builder/release
sudo chmod 0644 /etc/homelab-builder/release
```

`sudo tee` makes the file root's, and the builder user cannot create or change it. The `chmod`
lets that user read it, because `tee` can leave a file that only root reads. The builder logs
`cannot read /etc/homelab-builder/release` for such a file and leaves the gate open.

The next builder run closes the gate without asking Prometheus, then builds the deferred host
packages at the commit it chooses. To leave the override behind, remove it once the run has built
them:

```bash
sudo rm /etc/homelab-builder/release
```

A file that names an older commit, or no SHA at all, leaves the gate open. The builder logs
`rollout gate at <sha> closed` in `journalctl -u homelab-builder` when the gate closes. Shared
packages (`homelab-updater`, `homelab-tools`) never wait on the gate.

## Rolling a host back

The usual rollback is a revert on master. A version counts first-parent commits, so the
builder builds the reverted tree at a higher version, and each host installs it at its next
updater fire, a held host included.

To put one host on an older version at once, use the copy the pool keeps. The signer never
deletes a published `.deb`. On the host, from a LAN session:

1. Stop updates, or the next fire reinstalls the newest version:

    ```bash
    sudo systemctl mask --now homelab-updater.timer
    ```

1. List the versions the repository serves, and install the one wanted. The package's `postinst`
   runs reconcile against the older version.

    ```bash
    apt-cache policy homelab-<host>
    sudo apt-get install --allow-downgrades homelab-<host>=<version>
    ```

1. Once master carries a fix, unmask the timer as *Stopping updates on one host* describes.

## Rotating the archive key, or recovering from a revoked one

`Valid-Until` bounds how long a host accepts an old index signed by a working key. It does not
help once the key itself is revoked, because whoever holds the revoked key can sign a fresh
`Release`. A planned rotation follows the same steps, because every host must re-pin the new
key. Every step is **operator-only**, and each host step runs from a LAN session.

1. On each host, stop updates, so no host installs anything while it still trusts the old key:

    ```bash
    sudo systemctl mask --now homelab-updater.timer
    ```

    `HostUpdateStale` fires for each masked host once its limit passes, which is expected.
1. On daniel-box, set the builder hold (`sudo touch /etc/homelab-builder/hold`). Then generate
   the replacement key in the signer's GnuPG home, as the role's install arm does:

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg --batch \
      --pinentry-mode loopback --passphrase '' \
      --quick-generate-key "homelab archive signing key <homelab-archive@daniel-box>" \
      rsa4096 sign never
    ```

1. In a worktree, export the new key's public half over the committed keyring. Take its
   fingerprint from `--list-keys`.

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg \
      --export <new fpr> > hosts/keys/homelab-archive-keyring.gpg
    ```

    In the same commit, update the fingerprint pin, `ARCHIVE_FINGERPRINT` in
    `hosts/bootstrap-host.sh`.
    `tests/repo/docs/test_lan_facts_have_one_source.py::test_the_bootstrap_pin_is_the_committed_keyrings_key`
    fails until the two match. Copy the new private key into the break-glass kit, as
    [the break-glass doc](../recovery/break-glass.md) describes.
1. Delete the old key from the signer's home, because `builder-fingerprint` refuses a home that
   holds more than one key. Then stop the agent the commands started:

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg --batch --yes \
      --delete-secret-and-public-key <old fpr>
    sudo -u homelab-signer gpgconf --homedir /var/lib/homelab-signer/gnupg --kill gpg-agent
    ```

    Until the builder's next run rewrites `archive-key.fpr`, the signer has no key to sign with.
    A re-sign that falls due before then fails, and pages once with `sign`.
1. Merge the PR. A merge applies nothing under `hosts/`: the builder and the updater do.
1. Let the builder rewrite `/etc/homelab-builder/archive-key.fpr`. Its `ExecStartPre=+` script
   `builder-fingerprint` writes the file from the signer's GnuPG home on every run, so no
   other step is needed. A held builder still runs it. To write it now, run
   `sudo /usr/lib/homelab/builder-fingerprint`.
1. Release the builder hold (`sudo rm /etc/homelab-builder/hold`). The builder's keyring check
   now accepts the render, so the builder publishes a `homelab-updater` that ships the new
   keyring. The signer's recorded key no longer matches `archive-key.fpr`, so it re-signs the
   whole tree with the new key.
1. On each host, run `sudo ./bootstrap-host.sh <hostname>` from the commit that carries the
   new pin, with that commit's `hosts/keys/homelab-archive-keyring.gpg` copied beside it. Its key check verifies the keyring against that pin. It then installs the newest
   packages, whose `homelab-updater` ships the same keyring. Then unmask and start the timer:

    ```bash
    sudo systemctl unmask homelab-updater.timer
    sudo systemctl start homelab-updater.timer
    ```

A host whose `HostUpdateStale` still fires after the last step has not recovered.

## Rebuilding a cluster node

`hosts/bootstrap-host.sh` puts a stock Ubuntu install back on the package path. Every step in
this section is **operator-only**.

### What the packages do not hold yet

`homelab-daniel-box` holds the server's whole host half. `homelab-daniel-server`
holds the agent's join rules, the Longhorn host prerequisites, the `multipathd` blacklist and
the static LAN address. The address pin takes effect at the next boot, so
*Rebuilding daniel-box* and *Rebuilding daniel-server* each reboot before k3s starts. Neither
package touches LVM. The Ubuntu installer creates each node's one volume, `ubuntu-vg/ubuntu-lv`,
and step 2 below grows it.
No other LVM volume exists on either node.

### Preparing the installer on either node

1. To set up the installer's inputs, set the hostname to the node's inventory name, because step
   1 refuses any other. Wait for cloud-init and stop Ubuntu's first apt jobs, because they hold
   the `dpkg` lock that the script's install does not wait for. The stop waits for a running job to
   end. Then install what the next step and step 2 read before any package exists. Step 3
   installs `age` itself:

    ```bash
    cloud-init status --wait
    sudo systemctl stop apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service
    sudo apt-get update
    sudo apt-get install -y git gnupg curl
    ```

1. To give the root volume the whole disk, extend it. The Ubuntu installer creates the one LVM
   volume a node uses, `ubuntu-vg/ubuntu-lv`, and leaves it at about half the disk. Neither
   `bootstrap-host.sh` nor a package changes it, but the script's step 1 warns about a volume
   group with more than 10G unallocated. Skip this when `sudo vgs` shows no free space:

    ```bash
    sudo lvextend -l +100%FREE /dev/ubuntu-vg/ubuntu-lv
    sudo resize2fs /dev/ubuntu-vg/ubuntu-lv
    ```

1. Clone the repository from GitHub, or from the kit's repo bundle
   ([the break-glass doc](../recovery/break-glass.md), item 8). Copy the script and the keyring into one
   directory, because the script reads the keyring beside itself:

    ```bash
    git clone https://github.com/DanielH2018/server.git <clone>
    mkdir <dir>
    cp <clone>/hosts/bootstrap-host.sh <clone>/hosts/keys/homelab-archive-keyring.gpg <dir>/
    cd <dir>
    ```

1. To keep the node's existing age recipient, restore its key to `/etc/homelab/age.key` (root,
   mode 0600) before the first run. Otherwise step 3 creates a fresh key, and the host decrypts
   nothing until the key is a recipient. On daniel-server, follow *To restore it* in item 11 of
   [the kit](../recovery/break-glass.md). On daniel-box, follow *Re-keying a rebuilt daniel-box* in
   [the break-glass doc](../recovery/break-glass.md#re-keying-a-rebuilt-daniel-box), between
   the two script runs below.

### Rebuilding daniel-box

daniel-box serves the repository, so it builds its own packages from the clone.

1. Check that the wired network port has the name that `k3s_node_static_link` holds in
   `hosts/daniel-box/vars.yml`. The package pins the LAN address to that name, and new hardware
   can name its port differently:

    ```bash
    ip -br link
    ```

    If the name differs, change every place that names daniel-box's port in one PR. To list them,
    run this in `<clone>`. Some matches are only sample data in tests:

    ```bash
    git grep -nw eno1 -- hosts k8s
    ```

    These must change together:
    - `k3s_node_static_link` in `hosts/daniel-box/vars.yml`;
    - the name in two tests that fail otherwise,
      `hosts/lib/tests/host_baselines/test_box_k3s_host_half.py` and
      `hosts/tests/host_config/test_netplan_static_address.py`;
    - the wired-link alerts, which are generated from `k3s_node_static_link`. Once that variable is
      changed, run `uv run python scripts/dev/gen_host_rules.py` and commit the rule files it
      rewrites. Never edit them by hand;
    - the alerts' test cases in `k8s/roles/observability/tests/rules/host-checks.test.yaml`, which
      you edit by hand.

    `hosts/daniel-box/network/50-homelab-eno1.link` turns flow control off for the old network
    card, which it matches by PCI path. Compare that path with the new port's too.

    Merge the PR and pull the merge into `<clone>` before you go on. The script builds the package
    from a green commit of master, so an uncommitted edit does not count.

1. Install the k3s binary. The installer neither enables nor starts the unit:

    ```bash
    sudo ./bootstrap-host.sh daniel-box --until 4 --local-build <clone>
    ```

1. On a new cluster, skip this step, because k3s mints its own token at the first start and
   writes it over this file. **To restore etcd**, put the server token in place, from
   [the break-glass doc](../recovery/break-glass.md), item 2. Package files do not hold it.
   [The etcd restore doc](../recovery/k3s-etcd-restore.md) says why it must survive, and its
   restore commands hand the value to k3s:

    ```bash
    sudo install -D -m 0600 <token copy> /var/lib/rancher/k3s/server/token
    ```

1. Run the script to the end. `<clone>` must be a clone whose `HEAD` is a green first-parent
   commit of master:

    ```bash
    sudo ./bootstrap-host.sh daniel-box --local-build <clone>
    ```

1. Restore the archive signing key, which needs the `homelab-signer` user the package declares.
   Until the import, each builder run refuses with `reason="keyring"`, which is the intended
   state for a builder with no key. The next builder run writes
   `/etc/homelab-builder/archive-key.fpr`.

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg --batch --import <key copy>
    sudo -u homelab-signer gpgconf --homedir /var/lib/homelab-signer/gnupg --kill gpg-agent
    ```

1. To bring up the static LAN address, reboot before anything starts k3s. The package's netplan
   pin activates only at boot, and k3s binds etcd's listener to `server_ip`, which the package sets
   as [`node-ip`](https://docs.k3s.io/cli/server#k3s-server-cli-help). Without the address, k3s exits and
   restarts every few seconds. That kept the cluster down for about 70 hours in
   [#3882](https://github.com/DanielH2018/server/issues/3882). `k3s.service` is not enabled at
   this point, so the reboot does not start it:

    ```bash
    sudo reboot
    ```

    Reconnect at `server_ip` from `hosts/daniel-box/vars.yml`, then check two things:
    - the first read shows `server_ip` on the wired port. If it does not, do not start k3s.
      Compare the port's name with `k3s_node_static_link` again;
    - the second prints `rendered`. The reboot empties `/run`, where `homelab-secrets` writes the
      file that an etcd restore reads. If it prints nothing, read
      `journalctl -u homelab-secrets.service`.

    ```bash
    ip -4 addr show <k3s_node_static_link>
    sudo test -s /etc/rancher/k3s/etcd-s3.env && echo rendered
    ```

1. To restore etcd as well, do it now, while k3s is still stopped. Always restore it when
   daniel-server survives, because the snapshot names the volume copies on its disk
   ([the break-glass scenario](../recovery/break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives)
   has the order). A new disk holds no local
   snapshot, so the restore reads R2. `homelab-secrets` renders
   `/etc/rancher/k3s/etcd-s3.env` from the host's secrets, and the package links it there. Follow
   *Restoring* in [the etcd restore doc](../recovery/k3s-etcd-restore.md), which also reads the config the
   package installed.
1. **On a new cluster only**, move the CoreDNS marker aside before the first start. The package
   ships `/var/lib/rancher/k3s/server/manifests/coredns.yaml.skip`, and k3s never applies its
   bundled CoreDNS while that file exists. Flux's `source-controller` resolves GHCR through cluster
   DNS, so a first start with the marker leaves no CoreDNS, and Flux cannot fetch the `coredns` tag
   that replaces it. A cluster restored from etcd already holds the CoreDNS objects, so skip this
   step there:

    ```bash
    sudo mv /var/lib/rancher/k3s/server/manifests/coredns.yaml.skip /root/coredns.yaml.skip
    ```

1. Start k3s. No package enable link names `k3s.service`, and reconcile never starts a `windowed`
   unit, so this hand command is the only start on the package path. A link would start k3s at any
   reboot before the restores above, and this command also writes the link every later boot reads:

    ```bash
    sudo systemctl enable --now k3s.service
    sudo k3s kubectl wait --for=condition=Ready node/daniel-box --timeout=300s
    sudo systemctl start homelab-k3s-kubeconfig.service
    ```

1. **On a new cluster only**, put the marker back once k3s has created CoreDNS. The marker then
   releases CoreDNS to Flux's `coredns` tag, and `dpkg --verify` reads the package whole again:

    ```bash
    sudo k3s kubectl -n kube-system wait --for=create deployment/coredns --timeout=300s
    sudo mv /root/coredns.yaml.skip /var/lib/rancher/k3s/server/manifests/coredns.yaml.skip
    sudo dpkg --verify homelab-daniel-box
    ```

1. **On a new cluster only**, save the new server token before any agent joins. The token from
   the old cluster no longer joins an agent, because it names the old cluster's CA. Read the new
   one in your own terminal and save it in the password manager as item 2 of
   [the break-glass doc](../recovery/break-glass.md):

    ```bash
    sudo cat /var/lib/rancher/k3s/server/token
    ```

    Keep the old entry too, as long as you might restore one of the old cluster's snapshots. Then
    record the new token's hash by *Baseline the drift stamp* in
    [the etcd restore doc](../recovery/k3s-etcd-restore.md#baseline-the-drift-stamp-when-you-take-the-copy).

1. Check that the server came up with the flags the package's
   `/etc/rancher/k3s/config.yaml.d/50-homelab.yaml` sets. Each read has one expected answer:
    - the first prints daniel-box's `server_ip` from `hosts/daniel-box/vars.yml`.
      Any other address means k3s picked a second NIC, and every pod would dial the
      apiserver on it;
    - the second prints `etcd`. Without it, `cluster-init` did not take and k3s runs on SQLite;
    - the third prints nothing. A bundled Traefik, `svclb` or local-path pod means the `disable`
      list did not take;
    - the fourth prints `Encryption Status: Enabled`. Right after a start the supervisor can
      refuse with `secret-encrypt error ID 21789`, so repeat the read until it answers.

    ```bash
    sudo k3s kubectl get node daniel-box -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}'
    sudo test -d /var/lib/rancher/k3s/server/db/etcd && echo etcd
    sudo k3s kubectl -n kube-system get pods -o name | grep -E 'traefik|svclb|local-path-provisioner'
    sudo k3s secrets-encrypt status
    ```

    When the status's stage is not `reencrypt_finished`, Secrets written before the flag are still
    plaintext in etcd. Rotate the key, which re-encrypts every Secret. On k3s v1.30 and later,
    `rotate-keys` is the whole procedure, and bare `reencrypt` is invalid from the `start` stage:

    ```bash
    sudo k3s secrets-encrypt rotate-keys
    ```

    `rotate-keys` returns once k3s accepts the request, and the re-encryption runs in the
    background. Wait until the stage reads `reencrypt_finished`. The old role allowed five minutes:

    ```bash
    until sudo k3s secrets-encrypt status | grep -q reencrypt_finished; do sleep 10; done
    ```

    Restart k3s only after that wait returns, because a restart during the rotation strands it
    part-done:

    ```bash
    sudo systemctl restart k3s.service
    ```

1. Bring up Flux:
    - **On a new cluster**, follow [Bootstrapping Flux on a rebuilt
      cluster](flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster). The steps above stand
      in for that section's first command, which installs k3s. This page restates none of its
      steps.
    - **Then, on a new cluster only, refresh `k3s_readonly_token`.** A new cluster issues a new token
      for the read-only ServiceAccount, so the SOPS value belongs to the old cluster. Until this step
      lands, `kubectl` and the backup-health reader get 401, and `homelab-k3s-restart` cannot read the
      API. Once Flux has applied `cluster-base`, follow [the token's entry](secret-rotation.md) from
      reading the recreated value onward, skipping the deletion (**operator-only**). Reconcile then
      rewrites `~/.kube/config`.
    - **On a cluster restored from etcd**, the snapshot already holds `sops-age` and the Flux
      objects, so skip the bootstrap and read the Kustomization. Nobody creates
      `homelab-cluster-vars` by hand. When the Kustomization does not read Ready, replace `sops-age`
      with the current cluster key ([the break-glass doc](../recovery/break-glass.md), item 10).

    ```bash
    sudo k3s kubectl -n flux-system get kustomization cluster-vars
    ```

1. As the operator, apply the dotfiles. They install the per-user uv, `prek` and the pinned Python,
   which the host's `uv` units read because they run with `--no-python-downloads`. The chezmoi
   binary comes from `homelab-tools`, and the `homelab-daniel-box` package depends on the distro
   packages the dotfiles scripts want. The role's own record says the prompt flags did not stop
   `init` prompting on chezmoi v2.71.1, so run this from a terminal and answer `work = false`,
   `agent = false` and `profile = server` if it asks:

    ```bash
    /usr/lib/homelab/bin/chezmoi init --apply --promptBool work=false,agent=false \
        --promptString profile=server DanielH2018/dotfiles
    ~/.local/bin/uv python list --only-installed
    ```

1. To let `await_ci.py`'s CI wait and `renovate_agent` read an authenticated token, log in to GitHub,
   then apply the dotfiles once more. The `.gitconfig` template selects the `gh` credential helper
   only when `gh` is on PATH as chezmoi renders it, and a host whose first apply ran before `gh` was
   there holds the fallback:

    ```bash
    gh auth login
    /usr/lib/homelab/bin/chezmoi apply
    ```

1. To commit from the host, clone the repo and install its git hooks. No package or role runs this:

    ```bash
    git clone https://github.com/DanielH2018/server.git ~/server
    cd ~/server
    ~/.local/bin/prek install
    ```

### Rebuilding daniel-server

daniel-server installs from daniel-box's repository, so daniel-box and the repository must be up.

1. Check the address and the wired port's name, which a new machine or network card changes:

    ```bash
    hostname -I
    ip -br link
    ```

    The addresses must include `server_ip` from `hosts/daniel-server/vars.yml`. daniel-box opens
    the repository's port only to the hosts' own addresses, so from any other the script fails
    with `apt-get update of the homelab source failed`. If it differs, correct the router's DHCP
    reservation and reboot.

    The port must have the name `k3s_node_static_link` holds in the same file. If it differs,
    change every place that names the old port in one PR, which `git grep -nw enp88s0 -- hosts k8s`
    lists:
    - `k3s_node_static_link` in `hosts/daniel-server/vars.yml`;
    - `hosts/daniel-server/network/50-homelab-enp88s0.link`, its name and its entry in
      `hosts/daniel-server/package.yml`. The file matches the card by PCI path, so compare that
      path too;
    - `hosts/tests/k3s/test_k3s_agent_component.py`, which fails otherwise;
    - the wired-link alerts, which `uv run python scripts/dev/gen_host_rules.py` rewrites once the
      variable is changed, and their test cases in
      `k8s/roles/observability/tests/rules/host-checks.test.yaml`, which you edit by hand.

    Merge the PR, and wait until `uv run python scripts/diagnostics/probe.py builder` lists a
    `homelab-daniel-server` version built from the merge, before you run the script.

1. Read the token from [the break-glass doc](../recovery/break-glass.md), item 2, without echoing it, and run
   the script. On a new cluster, use the token you saved from that cluster in *Rebuilding
   daniel-box*, not an older entry. The installer writes both values to the agent's env file,
   `/etc/systemd/system/k3s-agent.service.env`, and the script never prints the token. A rerun that
   finds k3s installed skips the installer, so it never rewrites that file.

    ```bash
    export K3S_URL=https://<daniel-box server_ip>:6443
    read -rs K3S_TOKEN
    export K3S_TOKEN
    sudo --preserve-env=K3S_URL,K3S_TOKEN ./bootstrap-host.sh daniel-server
    ```

1. Rebuild the initramfs and reboot, before the agent starts. The reboot does two things:
    - It loads the i915 option the package ships. i915 loads from the initramfs, so
      `/etc/modprobe.d/i915.conf` reaches it only then, and QuickSync needs the GuC firmware the
      option enables.
    - It brings up the static LAN address. The package's netplan pin activates only at boot, and
      the agent's `node-ip` is `server_ip`, so an agent started on a DHCP address it does not
      hold fails to join.

    ```bash
    sudo update-initramfs -u
    sudo reboot
    ```

1. Delete the cluster's old entry for daniel-server **only if both conditions hold**:
    - The disk was replaced. **If daniel-server's disk survived, never run this delete**, because
      Longhorn's records tie the volume copies on that disk to this node.
    - The old entry still exists. On daniel-box, this read prints the entry, or `NotFound` when
      there is nothing to delete:

        ```bash
        sudo k3s kubectl get node daniel-server
        ```

    When both hold, delete the entry on daniel-box, before the agent starts:

    ```bash
    sudo k3s kubectl delete node daniel-server
    ```

    The node's password was on the old disk, and the cluster keeps a hash of it. k3s requires the
    same password from a node that returns under the same name, and deleting the node also deletes
    the hash ([k3s's page on node passwords](https://docs.k3s.io/architecture#node-password-secrets)).
    Nobody has rebuilt a node here, so the refused join is inferred from that page, not seen.

1. Check that the node holds `server_ip` on `k3s_node_static_link`, which
   `hosts/daniel-server/vars.yml` names. Then start the agent, for the same
   reason as on daniel-box, and read the node from daniel-box:

    ```bash
    ip -4 addr show <k3s_node_static_link>
    sudo systemctl enable --now k3s-agent.service
    ```

    ```bash
    sudo k3s kubectl wait --for=condition=Ready node/daniel-server --timeout=300s
    ```

1. From daniel-box, read the node's registration and its Longhorn node. Longhorn must be up, so
   on a new cluster this step waits for the `longhorn` tag in [Bootstrapping Flux on a rebuilt
   cluster](flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster). The first read prints
   daniel-server's `server_ip`. The last prints `true`, Longhorn's default, which lets the node
   hold replicas again:

    ```bash
    sudo k3s kubectl get node daniel-server -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}'
    sudo k3s kubectl -n longhorn-system wait --for=create nodes.longhorn.io/daniel-server --timeout=120s
    sudo k3s kubectl -n longhorn-system get nodes.longhorn.io daniel-server -o jsonpath='{.spec.allowScheduling}'
    ```

    When the last read prints `false`, re-enable scheduling, or Longhorn rebuilds no replica on
    the node:

    ```bash
    sudo k3s kubectl -n longhorn-system patch nodes.longhorn.io daniel-server --type=merge \
        -p '{"spec":{"allowScheduling":true}}'
    ```

1. From daniel-box, check the node's pod range. It must print `10.42.1.0/24`, because
   `k3s_cni0_gateways` and `k3s_flannel_node_ips` in `k8s/vars.yml` name daniel-server's addresses
   in that range. The cluster gives each node a range out of
   [`cluster-cidr`](https://docs.k3s.io/cli/server#networking) when it registers, so a node that
   was deleted and rejoined can get another one:

    ```bash
    sudo k3s kubectl get node daniel-server -o jsonpath='{.spec.podCIDR}'
    ```

    If it prints another range, the network policies and routes that name those addresses do not
    admit daniel-server. List the addresses with `git grep -nF '10.42.1.' k8s` in a clone, and
    change the ones that name the node through a merged PR.

1. From daniel-box, check that Longhorn accepts the disk. `allowScheduling` above is only a
   setting, and it can read `true` while Longhorn refuses the disk. This read is Longhorn's own
   status, and its line must start with `/var/lib/longhorn/ True`. Repeat it until it prints a line,
   because Longhorn fills the status in after the node joins:

    ```bash
    sudo k3s kubectl -n longhorn-system get nodes.longhorn.io daniel-server \
        -o jsonpath='{range .status.diskStatus.*}{.diskPath}{" "}{.conditions[?(@.type=="Ready")].status}{" "}{.conditions[?(@.type=="Ready")].message}{"\n"}{end}'
    ```

    If a replaced disk stays `False` and the message names a disk UUID, Longhorn still holds the
    old disk's ID. That can happen even after the delete above, because Longhorn refuses to drop
    its own record of a node that has replicas. Remove the old disk from the node and add it back,
    by [Longhorn's page for a replaced node that reuses its name](https://longhorn.io/docs/1.13.1/maintenance/maintenance/#reusing-the-node-name).
    Longhorn refuses the removal until scheduling is off for that disk and no replica is recorded
    on it. Those replicas died with the old disk, so they cannot be evicted and must be deleted.
    Never do this to a disk that survived.

1. As the operator, apply the dotfiles. They install the per-user uv, `prek` and the pinned Python,
   which the host's `uv` units read because they run with `--no-python-downloads`. The chezmoi
   binary comes from `homelab-tools`:

    ```bash
    /usr/lib/homelab/bin/chezmoi init --apply --promptBool work=false,agent=false \
        --promptString profile=server DanielH2018/dotfiles
    ~/.local/bin/uv python list --only-installed
    ```

1. To commit from the host, clone the repo and install its git hooks. No package or role runs this:

    ```bash
    git clone https://github.com/DanielH2018/server.git ~/server
    cd ~/server
    ~/.local/bin/prek install
    ```

1. Log the `claude` user in, and register its new signing key. A rebuilt host holds neither, and
   `fanout.py place launch` refuses a host whose key is not registered. Open a shell as `claude`,
   start `claude`, run `/login`, then exit:

    ```bash
    sudo machinectl shell claude@ /bin/bash -l
    claude
    ```

    Then print the public key, and add it to the agent's GitHub account as a Signing Key:

    ```bash
    sudo cat /var/lib/claude/.ssh/git_signing_ed25519.pub
    ```

    The same two steps are part of
    [bringing a peer up](../claude/sessions/claude-agent-user.md#the-fan-out-agent-on-daniel-server).

The agent keeps the server token, because k3s documents no switch to an agent-scoped token for an
agent that has already joined.

### Rebuilding with GitHub or GHCR unreachable

To rebuild without GitHub or GHCR, take every fetch from the break-glass kit:

- Clone from the kit's repo bundle: `git clone <bundle> <clone>`.
- Add `--offline <kit-dir>` to each `bootstrap-host.sh` run. The script checks each file against
  the pin the download path checks, and it refuses on a missing file or a mismatch, naming the
  file. [The break-glass doc](../recovery/break-glass.md), item 8, lists the directory's files. The script
  also skips both GitHub reads, so it prints that the clone is unchecked.
- For the Flux images and the cluster artifact, follow *Scenario: GitHub, GHCR or Sigstore is
  unreachable* in [the break-glass doc](../recovery/break-glass.md).

### The guest drill

The guest drill proves daniel-box's procedure above on production hardware. It passed on
2026-11-12 (run `20261112T165424Z`). The guest starts behind the staging network's egress fence, and
the drill checks the fence before it copies anything in. Three deviations from a real rebuild go in
before the install, and each dies with the guest:

- `/etc/rancher/k3s/config.yaml.d/90-drill.yaml` sets `node-ip` and `advertise-address` to the
  guest's own address, because a fenced guest must never hold `server_ip`. It also sets
  `etcd-s3: false`.
- A mask covers every timer, service and socket the packages ship, less the ones the install needs.
- One `ufw allow` rule admits ssh from the staging bridge, because the SSH limit rule would reject
  the orchestrator's polling. It carries no `homelab:` comment, so the UFW arm leaves it alone.

The drill never applies production's `prod` artifact. That would write to the ACME resolver, the
backup buckets, Healthchecks.io and Discord with real credentials.

To run it, use a checkout on daniel-server whose `HEAD` is a green first-parent commit of master,
with its environment built by `uv run python --version`. Then run, as root on daniel-server:

```bash
sudo /usr/lib/homelab/etcd-drill-prepare
sudo /usr/lib/homelab/etcd-restore-drill-vm --rehearse-bootstrap --repo <checkout>
```

The orchestrator renders daniel-box's packages from the checkout to learn which units to mask, and
the guest clones GitHub at that checkout's `HEAD`. The run's directory under
`/var/log/etcd-restore-drill/` holds each step's output, `masks.txt`, `bootstrap-verdict.txt` and
`bootstrap-state.txt`. The run writes no stamp and no textfile verdict, and its syslog tag is
`etcd-drill-bootstrap-drill`.

- **What it runs.** A transient guest on the `staging` network plays daniel-box, with the clone
  fetched from GitHub. The drill skips the token and key restores, so the guest holds no production
  credential. The guest is renamed `daniel-box` first, because step 1 refuses any other name.
  It also waits for cloud-init and stops the apt-daily jobs, because step 5's install does not
  wait for the `dpkg` lock. The
  deviations go in before the install, and k3s starts by hand:
    1. `bootstrap-host.sh daniel-box --until 4 --local-build <clone>`;
    1. the three guest-local deviations. The masks live under `/run/systemd/system`, and
       `coredns-host.service` stays unmasked, because step 6 refuses to stop systemd-resolved
       until it answers on 127.0.0.1;
    1. `bootstrap-host.sh daniel-box --local-build <clone>`;
    1. the new-cluster start: the guest moves the CoreDNS marker aside, runs
       `systemctl enable --now k3s.service`, waits for k3s to create Deployment `coredns`, then puts
       the marker back. The guest masks `homelab-k3s-kubeconfig.service`, so the drill skips its
       start.
- **What passes.** The guest has `homelab-tools`, `homelab-updater` and `homelab-daniel-box`
  installed, and `k3s.service` is the only k3s unit. `k3s kubectl get node daniel-box` reads
  Ready, and Deployment `coredns` reads Available. The four server reads above answer as
  expected, except that the InternalIP must be the guest's own address, which its `node-ip`
  deviation pins. The CoreDNS marker is back in place, and `ufw` is active.
  `bootstrap-verdict.txt` holds one line per read. The orchestrator polls that check over fresh
  ssh sessions. The rotation stage is printed but not judged, because a new cluster stays at
  `start` until `rotate-keys` runs.
- **Blast radius.** The drill creates one transient domain and its disk on daniel-server, and it
  takes CPU and memory from the agent node for one run. It uses the existing `staging` network and
  its fence. Every service keeps serving, because the guest reaches no LAN address. The rollback
  is the drill's own teardown.

## Adding a host

Steps 1 and 3 to 5 go in the host's first PR, and step 7 is a second PR. A host on another
architecture first needs `homelab-tools` built for it, and `bootstrap-host.sh` pins amd64 and
arm64 only. The `arm64` build ships only the tools daniel-pi0's packages name. To give a second
`arm64` host another tool, add the tool to `tools_on` in
`hosts/packages/homelab-tools/package.yml`.

1. Add `hosts/<host>/package.yml`. The renderer writes the host's `nfpm.yaml` from this file, so
   no spec is written by hand. Add a `units:` entry only for a unit that a process other than
   reconcile restarts, such as `{policy: windowed}`.

    ```yaml
    description: <host>'s homelab host package
    components: [reconcile]
    maintainer_scripts: [preinst, postinst, prerm]
    enable:
      homelab-updater.timer: timers.target
    ```

    In the same step, name the host in two more places. The renderer reads the inventory, and
    `bootstrap-host.sh` refuses a host that `HOSTS` does not list:
    - copy `hosts/_example/vars.yml` to `hosts/<host>/vars.yml`, which makes it an
      inventory host;
    - add the host to `HOSTS` in `hosts/bootstrap-host.sh`.
1. **Operator-only:** create the age key and read its public key. Run the script from the PR
   branch's copy, with the keyring beside it, as *Preparing the installer on either node* describes:

    ```bash
    sudo ./bootstrap-host.sh <host> --until 3
    ```

1. In `secrets/.sops.yaml`, add the printed key under `keys:`, as `<host>: <public key>`. The
   operator approves each change to that file.
1. **Operator-only**, when the tree names a secret for the host: add the host's key to that secret's
   file, and commit the file. To list the files, run
   `uv run python scripts/secrets_mgmt/secret.py check`, which names each one that lacks a reader's
   key. A host whose tree names no secret skips this step.

    ```bash
    cd /home/ubuntu/server/secrets && sops rotate -i --add-age <host key> values/<name>.sops.env
    ```

1. Add the host to every other set that names hosts:
    - `NAMED` in `scripts/validate/validate_lib/package_roots.py`, as `homelab-<host>`, which both
      `host_packages` scans read;
    - `NEVER_CANARY` in `hosts/lib/builder_rollout_gate.py`. This PR changes both
      `hosts/<host>` and `hosts/daniel-box`. Neither is a canary, so the builder publishes both
      packages together, and step 6 waits for daniel-box to install the rule below. Step 7
      decides whether the host becomes a canary;
    - an `apt-repo-<host>` rule under `ufw:` in `hosts/components/builder/component.yml`, or
      daniel-box's firewall refuses the host's `apt-get update` in step 6;
    - an `observability_expected_hosts` entry, described below, because
      `scripts/dev/gen_host_rules.py --check` fails an inventory host without one. The
      generator renders the host's `HostReconcileFailed` rule, and every other host-plane rule
      whose selector takes it, from that entry.

    `secret.py check` finds the host from `hosts/<host>/package.yml`, so it takes no edit.

    A host outside the cluster also needs its metrics to reach Prometheus, because the updater's
    series are textfile metrics:
    - ship a node exporter, as `hosts/components/pi-node-exporter/` does for daniel-pi0;
    - add a scrape job like `node-pi` to
      `k8s/roles/observability/templates/config/prometheus.yml.j2`, with `origin: <host>`;
    - add `<host>: {job: <scrape job>, limit_seconds: <seconds>}` to `observability_expected_hosts` in
      `k8s/roles/observability/defaults/main.yml`, with the limit above the host's longest
      updater gap;
    - run `uv run python scripts/dev/gen_host_rules.py` and commit the rule files it rewrites,
      which carry the host's `HostUpdateStale` rule.

    A new cluster node needs a k3s mode in `hosts/bootstrap-host.sh`. Leave it out of
    `NODES` in `hosts/lib/k3s_gates.py` unless it holds Longhorn replicas or runs the control
    plane, because a listed node that is down holds back every k3s upgrade and restart.
    `K8sOtherNodeNotReady` reports the node instead. A second or later agent also needs:
    - its `server_ip` appended to `k3s_agent_node_ips` in `k8s/vars.yml`, and a pair of
      `k3s-join-*` rules in `hosts/components/k3s-server/component.yml` that read it;
    - an `8472/udp` rule in its own package and in every other agent's, because flannel sends pod
      traffic between two agents directly. These rules and the join rules carry `keep: true`, so
      the address must be final before the merge;
    - a `10250/tcp` rule in its own package from each agent that can run metrics-server, as
      daniel-pi5 has from daniel-server;
    - beside each of these rules, one for the peer's `k3s_node_wifi_standby_address`, with a `when:`
      that drops it while the peer declares none;
    - every taint it joins with in `k3s_agent_node_taints`. kubelet applies a taint only when the
      node first registers.

    A node whose taint keeps the node-exporter DaemonSet off it ships its own exporter and takes
    the four metrics steps above, as daniel-pi5 does. Any other node needs only the last two, with
    job `node`: every host
    whose package enables `homelab-updater.timer` needs an `observability_expected_hosts` entry,
    and `scripts/dev/gen_host_rules.py --check` fails a host that has none.
1. **Operator-only**, after the merge: once the builder has published `homelab-<host>` and
   `homelab_host_applied_info{host="daniel-box"}` names the merge commit or a descendant, run
   the script to the end. daniel-box's firewall then holds the rule. To confirm the rule, check
   on daniel-box that the host's `server_ip` appears on port 8791:

    ```bash
    sudo ufw status | grep 8791
    ```

    ```bash
    sudo ./bootstrap-host.sh <host>
    ```

1. Once Prometheus reports `homelab_host_applied_info` for the host, decide whether it should
   be a canary. To make it one, open a second PR that moves it from `NEVER_CANARY` into
   `CANARY_ORDER`, after daniel-server. A host that applies more slowly than daniel-server
   stays in `NEVER_CANARY`, because a canary holds every other host's package until it
   reports. daniel-box runs the builder, the signer and the repository, so it is never a
   canary: a package that breaks daniel-box can stop the publish of its own fix.

`hosts/lib/tests/host_lib/test_host_census.py` fails when a directory under `hosts/` is missing from `NAMED`,
from both `CANARY_ORDER` and `NEVER_CANARY`, or from `HOSTS`, or has no key in `secrets/.sops.yaml`. It names the set. The `host_packages`
job builds a fixture host from step 1's file list, so the YAML block above stays one that renders.

## Upgrading a host's Ubuntu release

No package depends on one Ubuntu release, and the `host_packages` container suite runs on every
release the fleet runs or is moving to. One host moves at a time: daniel-server, then daniel-box.
daniel-pi0 moves on its own, at any time after daniel-server, and neither other host waits for it:
the Pi gets no work daniel-box or daniel-server could do (operator ruling, 2026-11-12), and its
arm64 Raspberry Pi image proves little about daniel-box. Each step is **operator-only**, apart from the
matrix PR.

The commands run in one of two shells. A command written with `sudo` runs from the operator's
`ubuntu` shell. A command written without `sudo` between *Open a root shell* and the reboot runs
in that held root shell. `kubectl` in the `ubuntu` shell uses the read-only kubeconfig at
`~/.kube/config`, which reads nodes, Longhorn nodes and snapshot records and changes nothing.
Every `k3s` subcommand needs root.

1. To make the host's package one the suite has tested on the target, merge a PR that adds the
   release to the `host_packages` matrix in `.github/workflows/ci.yml`, with the suite green. The
   PR makes the same edit to `.github/workflows/host-test-image.yml` and adds a
   `<release>-<arch> -` line per new leg to `hosts/lib/tests/container/image.pins`. No test
   compares those two files with `ci.yml`. Until that workflow has published the new release's
   image and a later PR copies its digest into `image.pins`, the new leg
   pulls the published tag or builds from the Dockerfile. Skip this step when the matrix already lists the
   release.
1. Stop updates on the host, as *Stopping updates on one host* describes, so no package installs
   during the upgrade. `HostUpdateStale` can fire while the timer stays masked, which is expected.
1. On daniel-pi0, mask every other timer that runs apt or restarts the host, from the `ubuntu`
   shell. Leave `watchdog.service` running: it runs no load test, so a busy upgrade does not
   trip it. The *Verify* steps unmask the timers.

    ```bash
    sudo systemctl mask --now homelab-apt-autoremove.timer \
      homelab-dpkg-purge.timer apt-daily.timer apt-daily-upgrade.timer homelab-reboot.timer
    ```

1. Install the updates the current release has pending, from the `ubuntu` shell.
   `do-release-upgrade` refuses to start while any are pending, with `Please install all
   available updates for your release before upgrading.` It also refuses while the host awaits
   a restart, with `You have not rebooted after updating a package which requires a reboot`.

    ```bash
    sudo apt update
    apt list --upgradable
    ls /var/run/reboot-required
    ```

    - When the list holds only Ubuntu packages, run `sudo apt full-upgrade`.
    - When it holds a `homelab-*` package, master published one while updates were stopped.
      Install it through the updater, never with apt, because only the updater runs
      reconcile: run `sudo systemctl start homelab-updater.service`, then list again.
    - When `ls` prints `/var/run/reboot-required`, run `sudo reboot`, then list again from a new
      `ubuntu` shell. daniel-box needed this on 2026-11-21 after a kernel update.

1. On a cluster node, pause system-upgrade-controller and check the cluster, both from daniel-box.
   The label stops a promoted k3s bump from starting a Job on the node. Go on only when the gate
   exits 0. daniel-box's restart runs at `k3s_restart_window` in
   `hosts/daniel-box/vars.yml`, so pick a quiet slot outside that window.

    ```bash
    sudo k3s kubectl label node <node> homelab/k3s-upgrade-paused=true
    sudo python3 /usr/lib/homelab/k3s_gates.py host --server https://127.0.0.1:6443 \
      --token-file /run/credstore/k3s_readonly_token \
      --ca-file /var/lib/rancher/k3s/agent/server-ca.crt
    ```

1. On daniel-box, take an etcd snapshot from the `ubuntu` shell, before the root shell opens.
   daniel-box is the only control-plane and etcd node, and the scheduled snapshots can be 12 hours
   old. `k3s etcd-snapshot` reads the server token under `/var/lib/rancher/k3s/server/`, so it
   needs root. Without `sudo` it looks under `~/.rancher/k3s/` and fails with
   `open /home/ubuntu/.rancher/k3s/server/token: no such file or directory`. The k3s binary lives
   at `/usr/local/bin/k3s`, which no apt package owns, so the release upgrade leaves k3s at the
   version that wrote the snapshot.

    ```bash
    sudo k3s etcd-snapshot save
    ```

    The save prints one `Unknown flag ... found in config.yaml, skipping` warning for each drop-in
    key that `etcd-snapshot` has no flag for, such as `disable` and `kubelet-arg`. Those warnings
    are expected.

    The save inherits the drop-in's `etcd-s3`, `etcd-s3-config-secret` and
    `etcd-snapshot-compress` keys, so k3s writes a compressed local copy and uploads a second
    copy to R2. The drop-in's `etcd-snapshot-name: offbox` names scheduled snapshots only. An
    on-demand save is named `on-demand-daniel-box-<unix-timestamp>.zip`. Record that name in the
    issue that tracks the upgrade: a restore takes it, and the runbook's *Listing while k3s is
    stopped* filters on the `offbox-` prefix, so that listing omits it.

    Confirm that both copies exist. The newest snapshot shows two rows with that name, one
    `file://` and one `s3://`, and each reads `true`. The read-only kubeconfig reads these records,
    so this command needs no `sudo`:

    ```bash
    kubectl get etcdsnapshotfiles.k3s.cattle.io --sort-by=.status.creationTime \
      -o custom-columns=NAME:.spec.snapshotName,LOCATION:.spec.location,READY:.status.readyToUse \
      | tail -2
    ```

    Then, from `~/server`, run the restore runbook's gates against the name. They check that the
    weekly listing drill passed and that the cluster token has an off-box baseline. Without that
    token no snapshot decrypts. The script exits 0 when all three gates pass. It runs as `ubuntu`
    without `sudo`: run as root, `uv run` writes root-owned files into the checkout.

    ```bash
    uv run python scripts/deploy_tools/runbook_gates.py etcd-restore <snapshot-name>
    ```

    Go on only when both `s3://` and `file://` rows read `true` and the gates exit 0. A restore
    follows *Restoring* in [`docs/recovery/k3s-etcd-restore.md`](../recovery/k3s-etcd-restore.md): the S3 form passes
    the bare name, and the local form passes the file's full path.
1. Open a root shell with `sudo -i` and keep it open. Every command from here up to the reboot
   runs in it, without `sudo`, unless its step names the `ubuntu` shell. The upgrade replaces
   sudo, so no step after this one depends on `sudo` working until the sudo check passes.
1. Copy aside the apt sources the host's packages own. `do-release-upgrade` writes
   `Enabled: no` into every source whose URI is not an Ubuntu mirror. That covers
   `homelab.sources`, which `homelab-updater` reads as its only source list. It also covers
   `github-cli.sources` on the cluster nodes and `homelab-google-chrome.sources` on daniel-box.
   Unowned files in the
   directory are left out, and `do-release-upgrade` disables those for good.

    ```bash
    install -d -m 0700 /root/pre-release-upgrade
    dpkg -S '/etc/apt/sources.list.d/*' | awk '{print $NF}' \
      | xargs cp -a -t /root/pre-release-upgrade/
    ls -l /root/pre-release-upgrade
    ```

    The listing holds only the files a package owns, so a source file that no package owns is
    missing from it by design.

1. On daniel-pi0, lift the `log2ram` hold for the run, in the root shell. A held package stays
   on the old release's version. Stop the timer that re-applies the hold daily, because the
   upgrade can run past its 05:05 UTC slot. The release upgrade ends in a reboot, which is the
   planned window the hold waits for: the boot remounts `/var/log` as a tmpfs, starts the
   timer, and `homelab-log2ram-hold.service` holds the package again.

    ```bash
    systemctl stop homelab-log2ram-hold.timer
    apt-mark unhold log2ram
    ```

1. Stop `do-release-upgrade` from removing the homelab packages. Once their source is
   disabled, it counts every `homelab-*` package as obsolete. It reads `/etc/update-manager/release-upgrades.d/*.cfg` over its own
   config, so this drop-in skips the removal:

    ```bash
    printf '[Distro]\nRemoveObsoletes=False\n' \
      > /etc/update-manager/release-upgrades.d/90-homelab.cfg
    ```

1. Upgrade the host. Do not reboot yet. `do-release-upgrade` runs inside a GNU screen window,
   so a dropped SSH session reattaches with `screen -r`. Keep a console on standby anyway. If it
   shows *Foreign Packages Installed*, answer `y`, because its default aborts the upgrade. At
   its closing `Restart required` prompt, answer `N`: the next two steps run before the reboot.

    ```bash
    do-release-upgrade
    ```

    On daniel-pi0 the upgrade takes about four hours (20:34 to 00:30 UTC on 2026-11-21 to
    2026-11-22), and the `ubuntu` SSH session can drop or stall under load. From a new session,
    `sudo screen -d -r` takes the window back. The `console-setup` character-set dialog
    appears there: Enter keeps the installed setting.

1. Put the sources back and remove the drop-in. Until this step runs, `homelab.sources` reads
   `Enabled: no`, so the updater sees no repository and the verify step's `dpkg --verify`
   fails. The copy gives `/etc/apt/sources.list.d` the staging directory's mode 0700, so the
   `chmod` restores 755, without which apt reports `Permission denied` for non-root reads.

    ```bash
    cp -a /root/pre-release-upgrade/. /etc/apt/sources.list.d/
    chmod 755 /etc/apt/sources.list.d
    rm /etc/update-manager/release-upgrades.d/90-homelab.cfg
    ```

1. Check that the upgraded sudo still reads the host-hardening drop-in, from the held root shell.
   From 26.04 on, `/usr/bin/sudo` is an alternative. `ubuntu-minimal` and
   `ubuntu-server-minimal` depend on `sudo-rs`, which registers at priority 50 against classic
   sudo's `/usr/bin/sudo.ws` at 40, so the upgrade selects sudo-rs. The host stays on sudo-rs.
   `/etc/sudoers.d/10-timestamp` sets only `timestamp_timeout=60`, which both implementations
   parse, so `visudo -c` passes and prints no `unknown setting` line. sudo-rs keeps one
   credential record per terminal.

    ```bash
    update-alternatives --query sudo
    visudo -c
    ```

    Then, from a second SSH session as the operator, run `sudo -k && sudo true`. It asks for
    the password once and prints no warning. If `visudo -c` fails or the second session's sudo
    refuses, select classic sudo from the held root shell and check again, then record the
    failure in the PR or issue that tracks the upgrade:

    ```bash
    update-alternatives --set sudo /usr/bin/sudo.ws
    visudo -c
    ```

    Do not edit `/etc/sudoers.d/10-timestamp` on the host. The `host-hardening` package owns
    it, so the verify step's `dpkg --verify` reports the edit and the next update restores the
    file. A setting either implementation's `visudo` refuses fails
    `hosts/lib/tests/host_baselines/test_pi_host_hardening.py::test_visudo_accepts_the_sudoers_file_and_rejects_a_broken_copy`.
    Reboot only once the second session's sudo works and the step that puts the sources back
    has run:

    ```bash
    reboot
    ```

    A host that rebooted before the sources went back takes that step from the `ubuntu` shell,
    before the verify step:

    ```bash
    sudo cp -a /root/pre-release-upgrade/. /etc/apt/sources.list.d/
    sudo chmod 755 /etc/apt/sources.list.d
    sudo rm /etc/update-manager/release-upgrades.d/90-homelab.cfg
    ```

1. Verify the host against the release, from a new `ubuntu` shell. The reboot ended the root
   shell, and the sudo check above proved `sudo` works. `lsb_release -rs` prints the target
   release, `dpkg --verify` prints nothing, and the reconcile start exits 0. `dpkg --verify` needs
   `sudo`: as `ubuntu` it reports every root-only file it cannot read as `missing`.

    ```bash
    lsb_release -rs
    sudo dpkg --verify homelab-tools homelab-updater homelab-<host>
    sudo systemctl start homelab-reconcile.service
    ```

1. On a cluster node, check that AppArmor labels the containers as it did before the upgrade.
   *AppArmor on a k3s node* explains each line. The first command prints the profile's opening
   line with `var/lib/rancher/k3s/data` in its attachment. The second prints nothing: a line it
   prints is a container with a stacked label. The third prints nothing either: a line it
   prints is a signal from runc that a container refused, and that container cannot be
   stopped. The fourth counts the denials since the boot. Read any it counts with the same
   `grep` without `-c`.

    ```bash
    grep '^profile runc ' /etc/apparmor.d/runc
    ps -eo label=,pid=,comm= | grep '//&'
    sudo grep 'apparmor="DENIED" operation="signal"' /var/log/audit/audit.log | grep 'comm="runc"'
    sudo grep -c 'apparmor="DENIED"' /var/log/audit/audit.log
    ```

    Also check that no pod is stuck in `Init`, from daniel-box. The stacked label held Traefik
    and Authelia there for 12 minutes on 2026-11-21 (issue 9833). The kernel log shows no
    denial, because auditd takes them, so read `/var/log/audit/audit.log` as above and never
    `journalctl -k`.

    ```bash
    kubectl get pods -A | grep Init
    ```

1. Resume updates as *Stopping updates on one host* describes, then run the updater once. Only the
   updater writes the two metrics the next step reads, so until this run they hold their
   pre-upgrade values. The run also installs whatever master published meanwhile.

    ```bash
    sudo systemctl start homelab-updater.service
    dpkg-query -W homelab-<host>
    ```

    When reconcile fails in this run, the updater writes `/var/lib/homelab-updater/hold`. A
    held host installs only a newer host package, and every other updater run exits 0 with `held
    since a failed reconcile` in its journal, so `dpkg-query` keeps printing the same version. A failed
    reconcile in the verify step writes no hold, because only the updater writes it, but the
    same failure here does. Read the cause in `journalctl -u homelab-reconcile`. When the fix is
    a newer host package, the host installs it once the builder has published it. To install it
    at once, clear the hold by hand:

    ```bash
    sudo /usr/lib/homelab/homelab-updater --clear-hold --install-newest
    ```

    When the failure was transient and the installed package is fine, run `sudo
    /usr/lib/homelab/homelab-updater --clear-hold` instead. It reruns reconcile against the
    installed package. *Clearing a host's hold* has both levers.

1. Read Prometheus. `homelab_host_reconcile_ok{host="<host>"}` reads 1, and
   `homelab_host_applied_info{host="<host>"}` carries the version `dpkg-query` printed.
1. On daniel-pi0, unmask the timers that the stop step masked, and check the watchdog.

    ```bash
    sudo systemctl unmask homelab-apt-autoremove.timer \
      homelab-dpkg-purge.timer apt-daily.timer apt-daily-upgrade.timer
    sudo systemctl start homelab-apt-autoremove.timer \
      homelab-dpkg-purge.timer apt-daily.timer apt-daily-upgrade.timer
    systemctl is-active watchdog.service
    ```

1. On a cluster node, remove the label from daniel-box. system-upgrade-controller resumes on the
   node.

    ```bash
    sudo k3s kubectl label node <node> homelab/k3s-upgrade-paused-
    ```

    If the k3s pin moved while the node was paused, follow
    [Check a node's binary after a pause](../recovery/upgrades/k3s-upgrade.md#check-a-nodes-binary-after-a-pause)
    once the node runs the new version.

1. On daniel-pi0, check the boot partition.
   `piboot-try` replaces `flash-kernel` from 26.04 on. It moves the boot assets into
   `/boot/firmware/current/` and puts `os_prefix` lines at the top of `config.txt`, keeping
   pi-tuning's lines. The first command lists the assets, and the second prints `2`.

    ```bash
    ls /boot/firmware/current
    grep -c -e '^gpu_mem=16' -e '^dtparam=watchdog=on' /boot/firmware/config.txt
    ```

A host that fails the verify step stays stopped, with its updater timer masked. When a package
fixes the failure, merge it and wait until the builder has published it, then take the resume
step: its updater run installs the fix before it reconciles. A host resumed before the fix was
published is already held, and it installs the fix by itself once that is published. Then continue
from the Prometheus read. A
host that fails the Prometheus read holds, so mask its timer again.
Either host keeps its pause label. Its rollback is a
rebuild on the previous release with `bootstrap-host.sh`. A cluster node follows *Rebuilding a
cluster node*, and the Pi takes `sudo ./bootstrap-host.sh daniel-pi0`.

## AppArmor on a k3s node

The `k3s-apparmor` component edits one line of `/etc/apparmor.d/runc` on daniel-box and
daniel-server. That file is the `apparmor` package's profile for `/usr/{bin,sbin}/runc`. It
carries `flags=(unconfined)` and confines nothing. The edit widens its attachment to
`/var/lib/rancher/k3s/data/*/bin/runc`, so k3s's runc runs under the label `runc`, where it
ran under the bare `unconfined`. A node on Ubuntu 26.04 needs that.

**What breaks without it.** Two things have to be true, and a 26.04 node has both.

- The `apparmor` package sets `kernel.apparmor_restrict_unprivileged_unconfined = 1` in
  `/usr/lib/sysctl.d/10-apparmor.conf`. Ubuntu 24.04's package leaves it at 0. Under 1, the
  kernel turns a profile change into a stack with `unconfined` when the task that makes it
  carries the bare `unconfined` label and lacks `CAP_MAC_OVERRIDE`.
- Ubuntu kernel 7.0.0-41 and later test that capability at `execve`, where earlier kernels
  tested it when runc asked for the change. runc asks while it holds every capability and
  executes the container's entrypoint after it drops them.

So every container process carries `cri-containerd.apparmor.d//&unconfined` where it carried
`cri-containerd.apparmor.d` before. Two classes of denial follow from the one label:

- **Signals and `ptrace` inside one container.** containerd's profile allows them for
  `peer=cri-containerd.apparmor.d`, and the stacked label is a different peer. rsync never
  ends a local copy, because its processes finish with SIGUSR2. `timeout` never kills its
  child. s6 and dumb-init cannot stop a service. The Go runtime's SIGURG and .NET's
  suspend signal are denied. `ps`, `pgrep` and `netstat` cannot read a peer's `/proc`
  entry. On 2026-11-21 the rsync in the `crowdsec-config-install` init container held
  Traefik and Authelia in `Init` for 12 minutes on daniel-box's first 26.04 boot.
- **Host profiles confine container binaries.** The `unconfined` half of the stack attaches a
  profile by path at each exec, as it does for a host process. 26.04 ships about 160
  profiles in `/etc/apparmor.d`. Its `mosquitto` profile denied the container's mosquitto its
  own config file, and its `wg-quick` profile killed `wg-quick up` in wg-easy.

Ubuntu exempts a runtime by naming it, and the `runc` profile is that name. k3s unpacks its
runc under `/var/lib/rancher/k3s/data/`, which the shipped attachment does not match. Issue
[9833] holds the audit-log evidence.

**The label has to be `runc`.** containerd's container profile takes a signal only from
`unconfined`, `runc`, `crun` and containerd's own label
(`contrib/apparmor/template.go` in containerd). A separate profile named
`homelab-k3s-runc` ran on both nodes for an hour on 2026-11-21. Containers started under it
with the right label, and none could be stopped: every `runc kill` was denied with
`peer="homelab-k3s-runc"`, and deleted pods stayed in `Terminating`.

**What the edit costs.** A process that executes k3s's runc gets a label the forced stack
does not apply to. Any local user can execute that binary, as any local user can execute
`/usr/sbin/runc` on an Ubuntu host with Docker. The shipped profile's `userns` rule covers
the k3s path too. The sysctl keeps its value for every other process on the host.
`/etc/apparmor.d/runc` is a conffile, and `53homelab-keep-conffiles` keeps the edited copy,
so a later `apparmor` package's change to that file does not arrive on its own.

**Reading the state.** The upgrade procedure's AppArmor step is the test. `ps -eo
label=,pid=,comm= | grep '//&'` prints each process with a stacked label. A denied signal
with `comm="runc"` in `/var/log/audit/audit.log` is a container that cannot be stopped. A
container started under the stacked label keeps it until its pod restarts.
`apparmor.service` loads the profile before k3s starts at boot. auditd takes the denials, so
`journalctl -k` shows none.

**The options that lost.**

- `kernel.apparmor_restrict_unprivileged_unconfined = 0` in `/etc/sysctl.d/` restores the
  24.04 behaviour for every process on the host, where the edit restores it for one
  binary.
- A container profile whose peer rules admit the stacked label fixes the signals and leaves
  the host profiles attaching inside containers. containerd merged that change on 2026-11-16
  ([containerd 14487]) and backported it to its 2.3 branch, which k3s follows. No containerd
  or k3s release carried it on 2026-11-21. A k3s that carries it changes nothing here: the
  edit keeps the label unstacked, so the added rules never match.
- Disabling each host profile that attaches inside a container needs a new entry for every
  profile a later `apparmor` package adds.
- Running pods with `appArmorProfile: Unconfined` removes a confinement layer from every
  workload.

Ubuntu tracks the kernel side as [Launchpad bug 2172640], which had no fix on 2026-11-21.

**The `who` profile.** 26.04's `/etc/apparmor.d/who` confines the host's own `who` and
includes no name-service abstraction. Each `who` run therefore logged a denial for
`/etc/passwd` and `/etc/nsswitch.conf`, about once a minute on both nodes (issue [9835]).
The `apparmor-who` component ships `/etc/apparmor.d/local/who` with
`include <abstractions/nameservice>` and reloads `apparmor.service` when the file changes.
Those lines would otherwise inflate the denial count the upgrade procedure reads.

[9833]: https://github.com/DanielH2018/server/issues/9833
[9835]: https://github.com/DanielH2018/server/issues/9835
[containerd 14487]: https://github.com/containerd/containerd/pull/14487
[Launchpad bug 2172640]: https://bugs.launchpad.net/ubuntu/+source/linux/+bug/2172640

## The signer's page

`homelab-repo-sign.service` pages once per new failure through
`homelab-alert@homelab-repo-sign.service`. A failure other than a refusal runs again after a
minute, and pages only when that run fails too. A repeat of the same failure exits 0, so the page does not
repeat every 2 minutes. Read `journalctl -u homelab-repo-sign` for the reason:

- **`refused staged/`.** A staged entry broke the refusal rule. It was a package not named
  `homelab-*`, a version that names a commit other than `staged/chosen`'s, a stray file, a
  symlink, or a malformed `chosen`. The signer published nothing, emptied `staged/`, and kept
  the set under `/var/lib/homelab-signer/refused/<UTC time>/`. Treat it as a builder defect,
  or as a render that tried to get something signed. Read the refused set and the builder's
  journal for that run before anything else. Once master carries the fix, reset the builder's
  published record, below, so the builder rebuilds the refused packages.
- **`key`.** `/etc/homelab-builder/archive-key.fpr` is missing or malformed. The next builder
  run rewrites it, or run `sudo /usr/lib/homelab/builder-fingerprint`.
- **`sign`.** `gpg` could not sign with the key `archive-key.fpr` names, usually because the
  signer's home no longer holds it. Compare `sudo -u homelab-signer gpg --homedir
  /var/lib/homelab-signer/gnupg --list-keys` with the file. The break-glass doc restores the
  key.
- **`index`.** `apt-ftparchive` failed. The journal line carries its stderr.
- **`io`.** A filesystem error, or a tool that would not start. The journal line names the
  path or the tool.
- **`staged`.** `/var/lib/homelab-builder/staged` is not a plain directory, for example a
  symlink. The signer touched nothing. Read `ls -la /var/lib/homelab-builder` and the
  builder's journal, then restore the directory with the role's apply.

A signer failure other than a refusal keeps `staged/`, and the next successful builder run
starts the signer again. A publish that fails before its index goes live removes the pool
files it had added, so no later re-sign indexes them. A failure after the index goes live,
such as a full disk while writing the metric, keeps them, because the live index lists them.

## The builder's pages

The builder pages once per new failure through `homelab-alert@homelab-builder.service`, after a
second run a minute later fails too.
`HostPackageBuilderStalled` (monitor-bridge's `host_packages` row) pages on a condition that
persists, in two cases:

- the builder's last good fetch of master is older than 30 minutes, or its series is absent.
  That covers a dead `homelab-builder.timer`, a missing token and a fetch that keeps failing;
- a commit of master has waited more than 7200 seconds to be built. The builder runs and
  exits 0 in each of these cases,
  so only the alert reports them.

The check's message names the `reason` and `sha` labels of
`homelab_builder_unbuilt_since_timestamp_seconds`, which name the case. The alert stays silent
while daniel-box's node exporter is down, because Scrape Targets pages that instead. Every procedure below that
edits the builder's state stops its timer first, so no run overwrites the edit:

```bash
sudo systemctl stop homelab-builder.timer
systemctl is-active homelab-builder.service   # repeat until it prints inactive
```

Start the timer again with `sudo systemctl start homelab-builder.timer`.

### `reason="ancestry"`: master was rewritten

The fetched tip does not descend by first parent from `last_built`, so the builder builds
nothing. Once the rewrite is understood and accepted, drop `last_built`, so the next run walks
from the new tip. The edit keeps the file's owner:

```bash
sudo python3 -c 'import json, pathlib; p = pathlib.Path("/var/lib/homelab-builder/state.json"); s = json.loads(p.read_text()); s.pop("last_built", None); s.pop("failure", None); p.write_text(json.dumps(s, indent=2, sort_keys=True))'
```

The next run builds the newest green commit within the walk bound. A version counts the
chosen commit's first-parent commits. A rewrite that shortened master therefore publishes
versions lower than the ones hosts hold, and hosts keep the newer ones until master's count
passes them. Compare `git rev-list --count --first-parent origin/master` with the published
versions before you start the timer.

### Resetting the published record after a signer refusal

The builder records each package's render under `/var/lib/homelab-builder/published/` when it
stages the package, before the signer accepts it. After a refusal those renders read as
published, so the builder does not rebuild them until their render changes again. With the
timer stopped, remove the record:

```bash
sudo rm -rf /var/lib/homelab-builder/published
```

Then drop `last_built` with the command in the `ancestry` section, so the next run rebuilds
every package. A package whose render did not change is published with the same content at the
new version, which costs each host one install.

### `reason="no-green"` that persists: master CI has had no green commit

The `sha` label names the oldest commit the builder has not built. It is not the last green commit, and not
always the commit that broke CI.

The first cause is that master CI has had no green commit since that `sha`: its runs failed,
were cancelled or have not finished. To read master CI, run:

```bash
uv run python scripts/diagnostics/probe.py landing
```

Get master green with a pull request, or re-run a cancelled run. The next builder run then
builds the newest green commit, with no edit to the builder's state.

The second cause is a renamed CI job: GitHub shows master green while the reason stays
`no-green`. The builder grades each commit over `CI_CONTEXTS`, which the role renders from
`ci_required_contexts`. No commit carries the old context, so no commit is ever green. Change
`ci_required_contexts` in `estate/vars.yml` to the new name, spelled exactly as `ci.yml`'s
`name:`, and merge that. The builder's
`builder.conf` and the `homelab-checkout-sync` unit both render the key, so neither changes
until a host package carries it. The updater installs the builder's copy once the builder
builds `homelab-daniel-box` with the new list.

### `reason="keyring"`

The keyring in `homelab-updater`'s render is absent, or its fingerprint differs from
`/etc/homelab-builder/archive-key.fpr`. The builder stages nothing, so no wrong keyring reaches
a host. Compare the fingerprint of the committed keyring with the file on daniel-box:

```bash
gpg --show-keys --with-colons hosts/keys/homelab-archive-keyring.gpg | grep '^fpr' | head -1
cat /etc/homelab-builder/archive-key.fpr
```

Restore a reverted keyring on master. Finish a key rotated on one side only with the rotation
procedure above. The first builder run after the fix builds.

### `reason="ci"`

The builder refuses to grade anything, because `CI_CONTEXTS` is empty or
`CI_ANCESTOR_WALK_MAX` is not a positive integer. Restore `ci_required_contexts` or
`ci_ancestor_walk_max` in `estate/vars.yml` and merge it.

### `reason="token"` and `reason="build"`

`token` means the settings carry no `GITHUB_TOKEN`, or the check-runs API refused the token with
401 or 403. Store a replacement with `secret.py set homelab_builder_github_token`
(**operator-only**). `build` is a render or an `nfpm` run that failed at the chosen commit. Its journal line
names the package, and the fix lands on master.

### `reason="tools"`: a `homelab-tools` pin did not verify

The builder could not fetch a binary that `hosts/packages/homelab-tools/package.yml` pins, or the
download's sha256 differs from the pin. It builds and stages nothing at that commit, and the
journal line names the URL and both digests. Read the line, then check the pin against the
release's checksum file:

```bash
journalctl -u homelab-builder -n 20 --no-pager | grep 'tools:'
```

A digest that differs from a freshly published release means the pin is wrong or the upstream
asset changed. Fix the pin on master: Renovate's manager moves a version and its digest together,
so a hand edit that moved only one is the usual cause. A fetch error alone (a 404 or a timeout)
clears on the next run once the URL answers. The builder keeps a verified download under
`/var/lib/homelab-builder/tools-cache/<sha256>` and checks it again on every use, so deleting
that directory only costs a download.
