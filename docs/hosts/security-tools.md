# Security Tools

The host packages install five security tools: rkhunter and AIDE look for tampering, auditd and
acct record what happened, and unattended-upgrades applies patches. This page says what each one
does, how to read its output and how to clear an alert.

| Tool | Hosts |
|---|---|
| rkhunter, auditd, unattended-upgrades | All four |
| AIDE | daniel-box, daniel-server |
| acct | daniel-box, daniel-server, daniel-pi0 |

daniel-pi0 runs no rsyslog, so on that host read `journalctl` where a command below reads a file
under `/var/log` that rsyslog writes.

---

## rkhunter (Rootkit Hunter)

**What it does:** Scans the system for rootkits, backdoors, and suspicious files. Checks whether
system binaries (`ls`, `ps`, `netstat`, etc.) have been replaced by trojaned versions, looks for
hidden processes or ports, and checks for files and directories that rootkits commonly create.

**Schedule:** Weekly, Wednesday at 2:00 AM, on every host. `homelab-rkhunter-check.timer` runs
`/usr/lib/homelab/rkhunter-check`, which writes the warnings to syslog tagged `rkhunter` and writes
a verdict textfile that `RkhunterScanFailed` and `CheckNotReporting` read.

**What the verdict means.** rkhunter exits 1 both when it finds a warning and when it fails, so the
script reads `/var/log/rkhunter.log` instead. A scan completed only if this run rewrote the log and
the log holds its `System checks summary`.

| Scan | Verdict | Message |
|------|---------|---------|
| completed, no warning, suspect file or possible rootkit | UP | the counts, all 0 |
| completed, `Possible rootkits` above 0 | DOWN | `possible rootkit found` with the counts |
| completed, `Suspect files` above 0 | DOWN | `suspect file found` with the counts |
| completed with a warning | DOWN | `rkhunter warned` with the counts and the first warning |
| did not complete | DOWN | rkhunter's exit code and its first error line |

No verdict for a week and 2 hours also pages, through `CheckNotReporting`, which means the timer
stopped running or the scan never finished. The script's verdict goes to syslog tagged
`rkhunter-check` as `status=<up|down> <message>`.

**Every warning pages.** `/etc/rkhunter.conf.local` allowlists the known benign warnings, so a
healthy week has none. The `DECIDED:` marker in
`hosts/components/integrity-scans/templates/rkhunter-check.sh.j2` holds the ruling.

### Clearing a warning

Find its cause first.

- **On daniel-pi0,** rkhunter reports a user or group added to `/etc/passwd` or `/etc/group` once,
  the week after a package or the operator adds it. Once you have confirmed the account is yours,
  run `sudo /usr/lib/homelab/rkhunter-check` again. rkhunter stored the new account list on the run
  that warned, so the rerun reads UP.
- **On daniel-box and daniel-server,** the `aide-scan` component ships
  `/etc/rkhunter.d/homelab-aide-owns-accounts.conf`, which turns off rkhunter's `passwd_changes`
  and `group_changes` tests. The AIDE check judges every account change there.
- **A benign warning that recurs every week** needs an `ALLOW*` line in
  `hosts/components/integrity-scans/templates/rkhunter.conf.local.j2`. The host package ships it
  after a merge.

### Proving the alert pages

Make rkhunter fail to start on one host and run the script by hand. `ionice` then cannot execute it
and exits 126 without touching the log. The script reads a second time after a minute, then the
verdict goes DOWN:

```bash
sudo chmod -x /usr/bin/rkhunter
sudo /usr/lib/homelab/rkhunter-check
sudo chmod +x /usr/bin/rkhunter
```

The verdict stays DOWN until the next run. To clear it, run `sudo /usr/lib/homelab/rkhunter-check`
again; a scan takes two to three minutes.

### Checking for findings

```bash
# From the weekly cron
sudo journalctl -t rkhunter-check --since -7d
sudo grep Warning /var/log/rkhunter.log

# Full interactive scan with detailed output
sudo rkhunter --check --nocolors --skip-keypress
```

The full log is always at `/var/log/rkhunter.log`. Warnings appear as `[ Warning ]` lines. At the
end of a run you get a summary:

```
System checks summary
=====================
Files checked: 147       Suspect files: 0
Rootkits checked: 497    Possible rootkits: 0
```

### The baseline after package upgrades

rkhunter warns about changed binary hashes after an upgrade. **The host handles routine upgrades.**
The `integrity-scans` component ships an apt hook,
`/etc/apt/apt.conf.d/91homelab-rkhunter-propupd`, that starts `homelab-rkhunter-propupd.service`
after every `dpkg` run, unattended upgrades included.

- The unit waits for apt to release the `dpkg` lock, runs `rkhunter --propupd`, and runs it again
  if `dpkg` changed packages meanwhile.
- A `dpkg` run that changed only `homelab-*` packages keeps the baseline and logs
  `rkhunter baseline kept`. Those packages ship none of the files rkhunter records.
- The unit compares `/var/lib/dpkg/status`, minus the `homelab-*` entries, plus rkhunter's config,
  against the copy from its last refresh.
- The component sets `APT_AUTOGEN="false"`, so rkhunter's own hook does not hold the `dpkg` lock.
- Check a refresh with `journalctl -t rkhunter-propupd`.

So the only file changes the weekly scan flags are ones that no trusted package event explains.

**Do not run this by reflex after an upgrade.** Reset the baseline by hand only after an intentional
change apt did not make, such as a manually installed binary or a hand-edited config in a watched
path, and only once you have confirmed the warning is yours:

```bash
sudo rkhunter --propupd
```

Running it to silence a warning you have not explained accepts whatever caused it, which is the
tampering the weekly `--check` exists to catch.

---

## AIDE (Advanced Intrusion Detection Environment)

**What it does:** Takes a cryptographic snapshot of selected parts of the filesystem (hashes,
permissions, ownership, timestamps) and reports any addition, change or deletion since that
snapshot.

**Schedule:** Weekly, Monday at 3:00 AM, on daniel-box and daniel-server, whose host packages list
the `aide-scan` component. `homelab-aide-check.timer` runs `/usr/lib/homelab/aide-check`, which
writes the report to syslog tagged `aide` and writes a verdict textfile that `AideCheckFailed` and
`CheckNotReporting` read.

Every `aide` command needs `--config=/usr/lib/homelab/aide.conf`. AIDE 0.18 has no default config
path, so without it the command exits with `ERROR: missing configuration` and checks nothing. That
file is the `aide-scan` component's own config, and AIDE reads nothing else: not Debian's
`/etc/aide/aide.conf`, and none of the snippets in `/etc/aide/aide.conf.d`.

It selects only the trees the check pages on: the system trees, `/etc`, `/var/spool/cron`, root's
shell startup files and every `authorized_keys`. Homes, `/var`, `/run` and `/srv` are not scanned.
Its groups and most of the few relaxed rules it carries are Debian's, copied verbatim, so the
baseline's entries keep their attributes. Two rules are this repo's, for the key and the icons
Google Chrome rewrites. `hosts/tests/host_checks/test_aide_config.py` holds the selection to
the check's paged regexes. `aide --config=/usr/lib/homelab/aide.conf --path-check=f:<path>` shows
whether a path is in.

### What the verdict means

The script runs `aide --update`, reads its exit code, and classifies each difference against the
package database:

| Exit | Differences | Verdict | Baseline |
|------|-------------|---------|----------|
| 0 | none | UP | advanced |
| 1-7 | every one explained, or outside the paged trees | UP, with the counts | advanced |
| 1-7 | at least one no package explains | DOWN, naming the first three | kept |
| anything else | not read | DOWN, with AIDE's first error line | kept |

No verdict for a week and 6 hours also pages, through `CheckNotReporting`, which means the timer
stopped running or the scan never finished.

Advancing the baseline after every UP run makes each report cover one week. A DOWN keeps the old
baseline, so the change stays in every report until someone reviews it.

### Which differences page

A difference pages when it falls in one of the groups below and no package explains it.

#### System trees

The system trees are `/usr` except `/usr/local`, `/bin`, `/sbin`, `/lib*` and `/boot`.

- A file pages unless a package owns it and its MD5 matches the package's.
- A package-owned symlink pages unless it still resolves to a package file.
- A distro link whose target is missing, such as the kernel headers' `rust` link into a package
  that is not installed, is explained when the target is in a system tree outside `/usr/local` and
  its owner has a `dpkg.log` entry since the previous baseline.
- A removed path pages while a package still owns it.

#### Package-owned files under `/etc`

A package-owned file under `/etc` pages when its content differs from the package's copy. An `/etc`
file no package owns is logged and does not page. These are explained:

- A `homelab-*` package's `/etc` link into `/run/homelab-secrets/`, where the secrets unit writes
  each secret.
- A conffile the host package's lines arm adds blocks to, such as the k3s kubeconfig block and the
  fleet's `oom_score_adj` block in `/etc/zsh/zshenv`, when the file holds each declared block once,
  between its markers and as declared, and the rest of the file matches the digest `dpkg` records.
- A conffile the arm makes only `line:` edits to, such as `login.defs` or `ufw/sysctl.conf`, when
  replaying those edits on the package's own copy gives the file. The lines they append may come in
  any order.

`/usr/lib/homelab/aide-originals` keeps that package copy for each installed version in
`/var/lib/homelab-aide-originals`:

- It fetches the copy from the configured archive at the start of a run that lacks one. That fetch
  is the check's only network call.
- It keeps a fetched copy only when its md5 matches `dpkg`'s digest. On every run it checks the
  installed version's kept copy against that digest, and replaces a copy that fails.
- It never deletes an older version's copy. A copy of an older version still explains the file:
  under `--force-confold`, an upgrade that changes the conffile upstream leaves the edited file
  built on the old copy.
- An upgrade before the check's first run on a host leaves no old copy to keep, so that file pages
  as `differs` until an operator restores the package copy.
  `hosts/components/aide-scan/CLAUDE.md` has the steps.
- A file whose package has no kept copy pages as `original unavailable`.

`hosts/tests/host_checks/test_aide_check_lines.py` holds both case tables.

#### Login, privilege, startup and code-loading files

These page whether a package owns them or not:

- sudoers, `/etc/ssh`, PAM and `/etc/security`, cron, `passwd`, `shadow`, `group`, `gshadow`
- the loader config (`ld.so.preload`, `ld.so.conf.d`), `/etc/environment` and the shell startup
  files (`/etc/profile.d`, `bash.bashrc`, root's)
- apt hooks in `apt.conf` and `apt.conf.d`, device rules in `/etc/udev/rules.d`, module config
- systemd units and drop-ins in `/etc/systemd/system`
- apt sources and keys (`sources.list`, `sources.list.d`, `trusted.gpg.d`, `keyrings`)
- `/etc/update-motd.d`, `/etc/init.d`, `/etc/rc.local`, everything in `/usr/local/sbin`, and every
  `authorized_keys`

Removing one pages too, and so does the removal of an enable link by `systemctl disable`. A removed
`.dpkg-dist` or `.ucf-dist` copy does not page.

**Units no package installs.** The host packages install their own units under
`/usr/lib/systemd/system`, which a package owns. The script's `ROLE_WRITTEN` names the units left
under `/etc/systemd/system` that no package installs: the k3s installer's `k3s.service` and
`k3s-agent.service` with their `.env` files. A file
`ROLE_WRITTEN` matches is passed over while no package owns it, and is judged like any packaged
file once one does. `hosts/tests/host_checks/test_aide_check_role_written.py` fails when the list
omits one of those installer files, and `test_aide_check_classify.py` in the same directory fails
when it passes over a unit that no package owns and the list omits.

**Account files.** A change to `passwd`, `group`, `shadow` or `gshadow` is explained when every line
that differs from the script's copy in `/var/lib/aide/accounts` belongs to a user the host
package's users arm declares in `/usr/lib/homelab/manifest.json`. All of these must hold:

- The user has its declared uid, home and shell, and the gid of its same-named group.
- That group's gid is its own and not 0, and its members are declared users.
- The user's `shadow` line holds no password, and its `gshadow` line no administrator or member.

Any other line pages. That covers a membership change to a group the setup script manages, such as
`ssh-users`, and the expiry the arm writes into an undeclared user's `shadow` line.
`hosts/tests/host_checks/test_aide_check_accounts.py` holds the case table.

**`authorized_keys`.** A new or changed file is explained when every line added or removed is a
whole line the package declares for that file, now or when the baseline advanced. The declared
lines are those the lines arm writes there, from the same manifest. For
`/var/lib/claude/.ssh/authorized_keys` they are those of
`/usr/lib/homelab/claude-agent/authorized_keys`, which `claude-agent-setup` installs as it. A line
with other options is another line, so it pages, and so does any change to a file with no declared
line. The script keeps its copies of the key files and of the declarations in
`/var/lib/aide/accounts`. `hosts/tests/host_checks/test_aide_check_authorized_keys.py` holds that
case table.

#### `/usr/local/bin` shadows

An added or changed `/usr/local/bin` entry pages when it is named like a command a package
installs, because root's `PATH` reaches `/usr/local/bin` first. The roles' own scripts there have
no such twin and are logged.

#### Ownership and mode changes

An entry in any of the groups above, or a package-owned `/etc` file, pages when its owner, group,
permissions, ACL or file capabilities change. A package digest cannot see any of them. `/etc`
itself counts as a startup path here, so no package run explains a change to its mode.

An `install` or `upgrade` entry in `dpkg.log` for a package that owns the path explains the change,
but never for a login, privilege or startup file, and for a `homelab-*` package only under `/etc`,
because those packages upgrade several times a day. The content is still checked against the
package's digest.

#### Files that package triggers regenerate

The `dpkg.log` entries since the previous baseline explain these, not a package run of any kind:

| Regenerated files | Entry needed |
|---|---|
| Initial RAM disk, kernel links, module index | kernel, `initramfs-tools` or `kmod` |
| GRUB's files | GRUB or kernel |
| EFI loaders under `/boot/efi/EFI/` | `grub-efi` or `shim` |
| A compiled `.pyc` | the package that owns its source, or Python itself |
| Other trigger caches | any package |

- The inode number of the EFI loaders is not checked, because vfat assigns new ones at every mount.
- No entry explains a regenerated file that a user other than root owns or can write.
- The window opens 6 hours before the previous baseline was written, so a package run during that
  scan counts.
- `/boot/grub/grubenv` is the one exact path exempt from the requirement, because GRUB rewrites it
  at every boot.

#### Links, diversions and the rest

- The top-level links `/bin`, `/sbin` and `/lib*` page unless they point at their `/usr`
  counterpart.
- A path at either end of a package diversion (`dpkg-divert`) must match the digest one of the two
  packages records.
- The rest of `/usr/local` is logged and never pages, because deploys rewrite it. Homes, `/var` and
  `/opt` are not scanned beyond the files listed above.

The script's header has the full lists, and its `DECIDED:` marker has the measurement behind them.

### Reviewing a DOWN

The journal lists every unexplained path with its reason, under `aide-check`:

```bash
sudo journalctl -t aide-check --since -7d | grep unexplained
```

The capped report can stop before an unexplained entry, so for the first 50 of them the script also
logs a `detail:` line with the entry's summary column, and a `detail:` line for each attribute that
changed, old and new, from the report's detail section. Those lines tell a content change from a
change of times or mode:

```bash
sudo journalctl -t aide-check --since -7d | grep 'detail: /etc/passwd'
```

A path whose reason ends in `original unavailable` had no package copy to replay the lines arm's
edits on. The same run's `not kept:` lines name why the fetch failed:

```bash
sudo journalctl -t aide-check --since -7d | grep 'not kept:'
```

A path that reads `differs from its package copy`, and that the lines arm edits, holds content the
declared edits do not produce. Content that predates the arm is one cause. To restore such a file
(**operator-only**):

1. Declare in the host package any line in the file that you want to keep.
1. Copy the kept copy, `/var/lib/homelab-aide-originals/<package>/<version>/<path>`, over the file.
1. Run `homelab-reconcile`, so the lines arm applies its edits again.
1. Review the next AIDE run and accept it.

Once every path is accounted for, accept the run's database as the baseline. This takes the scan
lock and moves `aide.db.new` over `aide.db`. It also moves the copies of the four account files,
which the run took before its scan, into `/var/lib/aide/accounts`. Each copy is mode 0600. A run
made before those copies existed leaves none, so the account rule above applies once a later run
advances the baseline. `--accept` scans nothing. When the last verdict was DOWN for unexplained
changes, it records the reviewed run as up, stamped with that run's time, so `AideCheckFailed`
clears. A DOWN for any other cause, such as a classifier that failed, stands until the next run:

```bash
sudo /usr/lib/homelab/aide-check --accept
```

It refuses when `aide.db` is missing, because a deleted baseline must stay an error rather than
become a fresh, trusted one. `hosts/bootstrap-host.sh` creates the first baseline.

The script logs at most 2000 report lines. A longer report ends with a `report truncated` line. To
see the rest, run the check by hand. Its verdict goes to syslog tagged `aide-check` as
`status=<up|down> <message>`.

Before the report, the script logs a `report by tree:` count line under `aide-check`, then the 15
trees with the most entries. A tree is the entry's directory, cut to its first three levels. Each
tree line carries its added, removed and changed counts, which show which tree a report's volume
comes from:

```bash
sudo journalctl -t aide-check --since -7d | grep -A15 'report by tree'
```

### Proving the alert pages

Force an error exit on one host and run the script by hand. Rename the database, run
`sudo /usr/lib/homelab/aide-check`, then put the database back. AIDE exits 18 at once, the script
reads a second time after a minute, and the verdict goes DOWN with
`open (read-only) failed for file '/var/lib/aide/aide.db'` in its message:

```bash
sudo mv /var/lib/aide/aide.db /var/lib/aide/aide.db.held
sudo /usr/lib/homelab/aide-check
sudo mv /var/lib/aide/aide.db.held /var/lib/aide/aide.db
```

The verdict stays DOWN until the next run. To clear it, run `sudo /usr/lib/homelab/aide-check`
again. That run scans every selected tree and takes a few minutes: 2 on daniel-box and 3 on
daniel-server in December 2026.

### Checking for findings

```bash
# From the weekly timer
sudo journalctl -t aide-check --since -7d

# Run a manual check, which leaves the baseline alone
sudo aide --config=/usr/lib/homelab/aide.conf --check
```

Output shows exactly what changed:

```text
AIDE found differences between database and filesystem!!

Summary:
  Added entries:   2
  Removed entries: 0
  Changed entries: 5

Changed entries:
f =.... mc..H.. . : /etc/ssh/sshd_config
f =...p mc..H.. . : /etc/passwd
```

The 19-character column on the left says what changed, in the order `YlZbpugamcinHAXSECF`: `p` =
permissions, `u` = user/owner, `g` = group, `H` = content hash, and so on. An added entry shows `+`
in every column and a removed one `-`.

The database lives at `/var/lib/aide/aide.db`. The first run (`aideinit`) takes several minutes.

---

## auditd (Linux Audit Daemon)

**What it does:** Kernel-level event logging — captures file access, privilege escalations, and
config changes directly from the kernel, bypassing userspace logging. It watches identity files,
SSH config, and sudoers.

**Watched paths and their keys:**

--8<-- "assets/generated/fragments/auditd-watches.md"

**Check for findings:**

```bash
# All audit events today
sudo ausearch -ts today

# Who touched sudoers
sudo ausearch -k actions

# Who touched SSH config
sudo ausearch -k sshd

# Who touched passwd/shadow/group
sudo ausearch -k identity

# Raw log
sudo tail -f /var/log/audit/audit.log
```

Each result shows the user, process, timestamp, and whether the action succeeded.

---

## acct (Process Accounting)

**What it does:** Records every command executed on the system — who ran it, when, how long it ran,
and how much CPU it used. It runs at the kernel level, so unlike bash history a normal user cannot
clear or disable it.

**Check for findings:**

```bash
# All recent commands, newest first
sudo lastcomm

# Filter by user
sudo lastcomm ubuntu

# Filter by command name
sudo lastcomm sudo

# Summary of resource usage by user
sudo sa -u
```

Output example:
```
bash    S   ubuntu   pts/0   0.00 secs Mon May 30 23:14
sudo    S   ubuntu   pts/0   0.01 secs Mon May 30 23:14
apt-get S   root     pts/0   2.34 secs Mon May 30 23:14
```

The `S` flag means the process ran with superuser privileges.

---

## unattended-upgrades (Automatic Security Patching)

**What it does:** Installs updates so a host does not fall behind on known-vulnerable packages. The
distro's `50unattended-upgrades` enables the **security** origins. A local drop-in
(`/etc/apt/apt.conf.d/52unattended-upgrades-local`) adds the release's regular updates, the
GitHub CLI repo and Google's Chrome repo, turns **automatic reboot off** (the weekly restart timer owns reboots), and removes
unused kernels and dependencies. `/etc/apt/apt.conf.d/20auto-upgrades` turns on the daily
package-list update, download and unattended run, with an autoclean every 7 days.

**Schedule:** Daily, through systemd's `apt-daily` and `apt-daily-upgrade` timers. On daniel-pi0 the
upgrade runs once a week, on Saturday at 05:20 UTC, so a security update waits up to six days there
(`hosts/components/pi-tuning/templates/apt-daily-upgrade-quiet-hour.conf`).

**Check for findings:**

```bash
# What was installed, and when
sudo grep -E 'Package|Install|Upgrade' /var/log/unattended-upgrades/unattended-upgrades.log

# Timer schedule and last run
systemctl list-timers 'apt-daily*'

# Dry-run what would be upgraded right now
sudo unattended-upgrade --dry-run --debug
```

> A lingering `/var/run/reboot-required` (for example, after a kernel update) is **intentional**:
> the weekly restart applies it, and nothing reboots the host automatically before then.

---

## Quick Reference

| Concern | Command |
|---------|---------|
| Sensitive file modified | `sudo ausearch -k identity` or `-k sshd` |
| Rootkit / backdoor suspicion | `sudo rkhunter --check` |
| Unexpected file change | `sudo aide --config=/usr/lib/homelab/aide.conf --check` |
| `RkhunterScanFailed` | `sudo journalctl -t rkhunter-check --since -7d` and `/var/log/rkhunter.log` |
| `AideCheckFailed` | `sudo journalctl -t aide-check --since -7d` |
| Unusual commands run as root | `sudo lastcomm` |
| Failed SSH logins | `sudo grep -E 'Failed\|Invalid user\|Connection closed by authenticating' /var/log/auth.log` |
| Auto-patch history | `sudo grep Install /var/log/unattended-upgrades/unattended-upgrades.log` |
| Any security cron warning | `sudo grep -E 'rkhunter\|aide\|apt-autoremove\|dpkg-purge' /var/log/syslog` |

## Why it works this way

- **2026-11-12.** A whole-root AIDE scan outgrew daniel-pi0's 456 MB, and the watchdog reset the
  board twice. The Pi runs no AIDE.
- **rkhunter allowlist.** Every host once warned every week from benign causes, so a real warning
  could not stand out. The allowlist let every warning page.
- **rkhunter's own apt hook.** It ran the baseline refresh inside apt and held the `dpkg` lock for
  about 2 minutes on the Pi. The refresh runs as its own unit for that reason.
