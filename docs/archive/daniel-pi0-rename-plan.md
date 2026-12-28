# Rename daniel-pi to daniel-pi0

**Status: done. The operator confirmed it on 2026-12-27, and all five slices followed from that day,
without waiting for the restart on 2027-01-03. The host is `daniel-pi0`.**

## Recommendation

Do the full rename, in five slices, on a weekday during the day. The one step that touches the Pi
takes a single command from the operator, and about 20 minutes with its checks. Home internet, DNS
and every service stay up.

The risk is low because of two facts, both checked for this plan:

- **The Pi keeps working under its old name for as long as needed.** Merging the rename changes
  nothing on the Pi. The Pi moves only when its own hostname changes.
- **One package can take over from the other without a removal.** A test with `dpkg` and two small
  stand-in packages showed the new one taking every file, and the old one vanishing, with no
  removal step run. Slice 1 repeats it with the real packages.

The Pi is a Raspberry Pi Zero 2 W, and `daniel-pi5` is a Pi 5. This plan assumes that is the reason
for `pi0`. If the reason is something else, tell me, because it can change the plan.

## What stops, and for how long

**The Pi serves no DNS.** Pi-hole runs in the cluster, in two copies, so the rename does not touch
the resolver on the Pi's side.

| What | When | How long |
|---|---|---|
| Home internet, DNS and all cluster services | never | none expected |
| Pi-hole, which restarts for a new name in its config | slices 1 and 5 | one copy at a time, so the other answers |
| Backup VPN on the Pi (51822/udp) | slice 4 | seconds during the swap, then a few minutes for the test restart |
| Waking the servers after a power cut | slice 4 | up to a few minutes, twice |
| The Pi's outside view of the servers (edge probe, metrics, logs) | slice 4 | a few minutes |
| The main VPN on daniel-box | never | none |

A normal package run on the Pi takes 20 to 60 seconds of work, and the longest in the four days
before this plan took 163 seconds. Allow 10 minutes for the swap.

## When to do it

**Any Tuesday to Thursday, between 9 am and 4 pm Central.** Slices 3 and 4 belong in one sitting.

Times to avoid, in Central winter time:

| Time | Why |
|---|---|
| Sunday, midnight to 2:15 am | The Pi installs kernels at midnight, every host restarts at 1:30 am (07:30 UTC), and no deploy runs until 2:15 am |
| Friday, about 11 pm to 1 am Saturday | The Pi's weekly package upgrade |
| Any night, 9 pm to midnight | The Pi's daily updater run and its `apt` jobs |

Two sessions are editing `k8s/roles/homepage/`, `docs/` and `mkdocs.yml` on 2026-12-27. Slice 3
touches about 330 files, so it waits until they have landed.

## How the Pi moves from one package to the other

The Pi's updater installs the package named `homelab-$(hostname)`. The new package also refuses to
install on a host with another name. So the hostname is the switch:

```text
before     hostname daniel-pi     updater looks for homelab-daniel-pi
                                  homelab-daniel-pi0 is published and ignored
switch     hostnamectl set-hostname daniel-pi0
after      hostname daniel-pi0    updater looks for homelab-daniel-pi0, finds none installed,
                                  installs it, and runs reconcile
```

What the test showed for each way of declaring the new package:

| Declared in the new package | Result |
|---|---|
| nothing | The install fails: `/etc/resolv.conf` belongs to the old package |
| `Replaces` and `Conflicts` | The old package's removal script runs, which stops every `homelab-*` unit, the VPN included |
| **`Replaces` only** | The new package takes every file, the old one disappears, and no removal script runs |

This works only when the new package ships every file the old one ships. A trial render of both
gave the same 173-file list. If one file were missing, the old package would stay half in place.
So slice 3 changes no file list, and Claude compares both
lists before it merges.

**Never remove the old package first.** That stops the Pi's services and deletes its
`/etc/resolv.conf` and ssh settings.

**The way back needs the same line in the old package.** In the test, an old package without
`Replaces` installed but did not take its files back. Slice 1 therefore puts the line in the last
`homelab-daniel-pi` too. The repository never deletes a published package, so that copy stays
available.

These parts behave as follows, and none needs a special step:

- **The 15-minute poll** also reads the hostname, so it installs the new package by itself if the
  operator changes the name and stops there.
- **reconcile** restarts the units whose files changed. About 20 unit files name the package in a
  comment, so their units restart once. The firewall rules, the age key and the ssh keys stay.
- **The builder** publishes daniel-server's package first and waits for it to apply. The new Pi
  package appears after that.
- **`promote`** handles only the cluster and does not name the Pi.
- **`land.sh`** ends slice 3 with `deferred`, because it finds no updater armed on a host called
  `daniel-pi0`. That is the expected answer. Running it again after slice 4 must end clean.

## The slices

Each slice leaves a working home, and work can stop after any of them.

### Slice 1: prepare, with both names working

Status: done, in [#13735](https://github.com/DanielH2018/server/pull/13735) (`d9c5d9012`).

```diff
 scripts/renderer/          + a `replaces:` field for a host package
 hosts/daniel-pi/           + replaces: [homelab-daniel-pi0]
 hosts/components/pi-ssh-name/
-  <address> daniel-pi
+  <address> daniel-pi daniel-pi0        (the same line, rewritten in place)
+  the pinned ssh key under both names
 k8s/roles/pihole/          + daniel-pi0.lan beside daniel-pi.lan
 k8s/roles/loki-homelab/    ~ the Pi's log rules accept either name
 k8s/roles/airflow/         ~ the Pi's daily row becomes optional
 scripts/dev/fanout_lib/    ~ a host pattern that a text replace would miss
 container test suite       + a real swap, forward and back, with systemd and apt
```

- **Why the log rules change:** `LokiPiLogsSilent` fires the moment no logs carry the new name.
- **Why Airflow changes:** its nightly check needs a full day under one name, so the day of the
  rename would fail under either.
- **Proof:** the container swap passes both ways. On the live system, `ssh daniel-pi0 hostname`
  works from daniel-box and daniel-server and prints `daniel-pi`. `daniel-pi0.lan` resolves. The Pi
  reports the new `homelab-daniel-pi` version with a successful reconcile.
- **Way back:** revert the pull request. The rename has not begun.

### Slice 2: dotfiles, with both names working

Status: done, in [dotfiles #1724](https://github.com/DanielH2018/dotfiles/pull/1724) (`a67a41f2`). The operator
still owes `chezmoi update` on the PC and the Mac.

About 20 files name the host. The live ones are the ssh client config, the terminal launcher, the
host lists in `.chezmoiignore` and `settings.base.json`, and claude-guard's trusted-host table and
its Pi hint. Add the new name beside the old one, and extend the tests that list hosts. chezmoi is
not installed on the Pi, so nothing there changes.

The key file on the operator's machines keeps its name, `~/.ssh/daniel-pi`. Client machines connect
by address, so no host-key question appears.

- **Operator step,** on each machine with these dotfiles: `chezmoi update`
- **Proof:** `ssh daniel-pi0 hostname` works from the PC and the Mac.
- **Way back:** revert the pull request, then run `chezmoi update` again.

### Slice 3: rename in the repository

Status: done, in [#13739](https://github.com/DanielH2018/server/pull/13739) (`cecc2e3b1`).

```diff
-hosts/daniel-pi/
+hosts/daniel-pi0/            package.yml says replaces: [homelab-daniel-pi]
 scripts/, hosts/, k8s/       the name in code, tests, rules and checks
 secrets/.sops.yaml           the label of the Pi's public key, not the key
 docs/                        live pages, then the generated pages by their generators
```

Order on the day:

1. Claude confirms that the Pi runs the newest `homelab-daniel-pi`, is not held, and that no deploy
   hold is set.
2. The operator renames the check in Healthchecks.io: open `weekly-reboot-daniel-pi`, and change
   its name and slug to `weekly-reboot-daniel-pi0`. This keeps its history and schedule. The
   weekly restart fails to report if this is left undone on Sunday.
3. Claude merges and runs `land.sh`, which ends `deferred`.
4. Claude waits until the repository serves the new package:

    ```bash
    uv run python scripts/diagnostics/probe.py metric 'homelab_repo_published_info{package="homelab-daniel-pi0"}'
    ```

- **Proof:** Flux settles, `probe.py targets --pi` reads the Pi as up under the new name, and the
  command above names the merge or a later commit. The Pi still runs untouched under its old name.
- **Way back:** revert the pull request and rename the check back. The Pi needs nothing. The revert's
  own landing can end `deferred`, because an unchanged old package is not published again.
- **If it must pause here:** the Pi is safe but gets no package updates until slice 4. The
  Healthchecks.io name must match what the Pi sends, so rename the check back before Sunday.

### Slice 4: the Pi itself

Status: done on 2026-12-27. The Pi restarted under the name `daniel-pi0` with no failed unit, and the
second `land.sh` ended `settled`.

**Before starting:** be on the home network or the main VPN, not on the Pi's backup VPN, because
that VPN restarts.

1. Change the name and install the new package. The command returns when the update has finished:

    ```bash
    ssh -t daniel-pi 'sudo sed -i "s/^127\.0\.1\.1[[:space:]].*/127.0.1.1 daniel-pi0/" /etc/hosts && sudo hostnamectl set-hostname daniel-pi0 && sudo systemctl start homelab-updater.service; hostname; dpkg -l "homelab-*" | grep ^ii'
    ```

    Expect `daniel-pi0`, then one `ii` line each for `homelab-daniel-pi0`, `homelab-tools` and
    `homelab-updater`. **`homelab-daniel-pi` must not be listed.** If it is, stop and tell
    Claude. Do not remove it, because removal stops the services.

2. Restart the Pi once while someone is watching, instead of finding a surprise on Sunday:

    ```bash
    ssh -t daniel-pi0 'sudo systemctl reboot'
    ```

3. After about five minutes, check it:

    ```bash
    ssh daniel-pi0 'hostname; systemctl --failed; systemctl is-active homelab-wireguard.service homelab-pi-power-wake.timer'
    ```

    Expect `daniel-pi0`, no failed units, and `active` twice.

4. On a phone with Wi-Fi off, turn on the backup VPN and open a home page.

- **Proof, read by Claude:** `homelab_host_applied_info{host="daniel-pi0"}` names the merge or
  later, its reconcile reads 1, logs arrive with `machine="daniel-pi0"`, no alert names the Pi, and
  a second `land.sh` ends clean.
- **Way back:** the same command with the old name. It installs the last `homelab-daniel-pi`, which
  takes its files back. Then revert slice 3.

    ```bash
    ssh -t daniel-pi0 'sudo sed -i "s/^127\.0\.1\.1[[:space:]].*/127.0.1.1 daniel-pi/" /etc/hosts && sudo hostnamectl set-hostname daniel-pi && sudo systemctl start homelab-updater.service; hostname; dpkg -l "homelab-*" | grep ^ii'
    ```

**The name survives a restart.** cloud-init on the Pi can set a hostname at boot, but its code
leaves a name alone once a person has changed it. The Pi is in that state: cloud-init last set
`ubuntu`, and `daniel-pi` has survived every restart since, 2026-12-27 included.

### Slice 5: remove the old name

Status: done, in [#13741](https://github.com/DanielH2018/server/pull/13741) and [dotfiles #1725](https://github.com/DanielH2018/dotfiles/pull/1725).
The Airflow row landed by itself, after the nightly run for 2026-12-27, because that day has
readings under both names.

- Drop `daniel-pi` from ssh, Pi-hole and the dotfiles. The `/etc/hosts` line is rewritten in place,
  so nobody edits it by hand.
- Return the log rules to one name, and make the Pi's Airflow row required again.
- Drop the `replaces:` line. After this, the quick way back in slice 4 needs slice 1 again.
- Add a check that fails when `daniel-pi` returns outside the archive and the old decision records.
- Update Claude's memory files. Five live ones name the host, with eight mentions.
- **Proof:** the check passes, and the weekly restart reported under the new name.
- **Way back:** revert.

## Where the name lives

Count at commit `15bf888ee`: 354 tracked files hold `daniel-pi` on 1,367 lines, `daniel-pi5` left out.

| Place | What happens |
|---|---|
| Hostname and the Pi's `/etc/hosts` | Change in slice 4 |
| Machine ID, ssh host keys, address | Stay. The router's port forward and address reservation go by address and hardware, so the router needs no change. Its device list can show the new name later |
| ssh access to the Pi | Stays. Its login keys are limited by the callers' addresses, not by the Pi's name |
| `/etc/hosts` and the pinned key on both servers | Both names in slice 1, the new one alone in slice 5 |
| Age key | The key stays. Only its label in `secrets/.sops.yaml` changes, so no secret is encrypted again. The label must match the host's folder, so it changes in slice 3 |
| Prometheus | `origin` and `instance` change when slice 3 deploys. The `host` label comes from the Pi and changes in slice 4 |
| Alert rules and Alertmanager | Change in slice 3. The rule files are generated, so the generator runs again |
| Grafana | Seven mentions, all in descriptions. No query names the Pi |
| Loki | The `machine` label changes in slice 4 |
| CrowdSec's ban test | Goes by address. Its text changes, so it runs again in slice 3 |
| Healthchecks.io | One check, renamed by the operator in slice 3 |
| Backups | None are stored under this name |
| GitHub | No repository variable holds it, and a search found no open issue with it |
| Rebuild guide, bootstrap script | Change in slice 3 |

**History under the old name:**

- **Metrics** stay for up to 30 days, and **logs** for 31. Graphs show two lines, the old one ending where the
  new one starts. After that, only the new name is left.
- **The Airflow warehouse** keeps the old rows for good, and new rows start under the new name.

**What keeps the old name on purpose:**

- Everything in `docs/archive/`, which records what was true then.
- The two decision records with the name in their file names, 0013 and 0052. Other pages link to
  them. Record 0052 is in force, so it gets one line that gives the new name and date.
- Git history, old pull requests, and dated incident notes.

## What can go wrong

| Risk | Chance | What limits it |
|---|---|---|
| The old package stays half installed | low | The file-list comparison, the container swap, and the check in slice 4 |
| The Pi runs short of memory during the install | low | It is one normal package update, away from the nightly jobs |
| A place that builds the name from parts is missed | medium | The trial below found the known ones, and slice 5 adds a check |
| Another session adds the old name while this runs | medium | Slice 3 starts from fresh master and is merged the same day |
| The Pi does not come back from the restart | low | The restart is supervised. The main VPN and all services do not depend on the Pi |

**Trial run.** A plain text replace on a throwaway copy changed 1,295 lines in 327 files, and the
new package rendered. Of about 16,350 tests, 6 failed.
None is a surprise: one generated file set to rebuild, two tests about links to the decision
records that keep their names, one host pattern, one column width, and one that failed only because
the copy sat in a scratch folder. The container suite did not run on the copy, so the real swap is
proven in slice 1, not yet.

## Is it worth it

The gain is one clear naming scheme: Pi Zero is `pi0`, Pi 5 is `pi5`, and a search for one no
longer finds the other. Nothing runs better for it. The cost is five or six pull requests, one of
them about 330 files wide, about 20 minutes of the operator's time plus one console edit, a short
gap in the backup VPN, and a month of split graphs.

**A smaller option:** do slices 1 and 2 only, without the package and Airflow parts. `ssh daniel-pi0`
and `daniel-pi0.lan` then work and the terminal tab shows the new name, for about ten files and no
risk to the Pi. Alerts, dashboards and docs still say `daniel-pi`, so the home has two names for one
machine. That is why the full rename is the better choice if the name matters at all.

## Questions for the operator

Saying yes to the plan accepts every recommendation here.

1. **Full rename, or only the extra name?** Recommended: the full rename.
2. **Which day?** Recommended: slices 1 and 2 as soon as they are ready, then slices 3 and 4 on the
   first Tuesday to Thursday that suits, once the two docs sessions have landed. **The operator
   chose 2026-12-27 instead.** The first Sunday restart is then 3 January.
3. **How long does the old name keep working?** Recommended: until the first Sunday restart after
   the swap has gone well.
4. **May the label in `secrets/.sops.yaml` change?** Changes to that file need approval.
   Recommended: yes. The key itself stays.
5. **Rewrite the old rows in the Airflow warehouse?** Recommended: no. The records are true as they
   stand.
6. **Rename the two old decision records?** Recommended: no. Keep the file names and add the note.
