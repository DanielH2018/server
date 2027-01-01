# Memory Limits for Claude Sessions

Claude sessions, and the test runs they start, can use most of a host's memory. That slows k3s on
the same host until it exits. So the sessions of each host, called the fleet, share one memory and
CPU bound on `user.slice`, and the homelab's own services are protected from them. This page lists
the limits, says how to check them, and says why they are shaped this way.
`hosts/components/claude-code/CLAUDE.md` holds the rules for editing the component.

| Limit | daniel-box | daniel-server |
|---|---|---|
| Fleet `MemoryHigh` (throttles) | 13G | 24G |
| Fleet `MemoryMax` (kills) | 14G | none |
| Fleet swap, `MemorySwapMax` | 2G | 2G |
| Fleet `CPUWeight` | 20 | 20 |
| Fleet `oom_score_adj` | 1000 | 1000 |
| k3s swap | 0 | unlimited |
| Placement floor for fan-out batches | 8 GiB `MemAvailable` | none |

## The phone check no test can run

Start a host by hand and create a session from the phone:

```bash
claude rc --spawn=worktree --permission-mode auto --capacity 2
```

Create a **new** session from the phone, not the one already waiting. `--create-session-in-dir` is on
by default, so one session is pre-created in the host's own directory; using that proves the
connection works and never exercises the spawn path at all. Then confirm four things, the first of
which cannot be checked from the repo:

| Check | Why it decides something |
|---|---|
| A spawned worktree does not demand a workspace-trust dialog | Nobody can answer that dialog from a phone. If it appears, `claude_code_rc_spawn_mode: same-dir` is the fallback. |
| The branch lands as `worktree-<name>` under `.claude/worktrees/` | Determines whether the worktree pruner collects them or they accumulate. |
| The host does not fight terminal sessions for Remote Control | Every terminal session on the host also claims Remote Control via `remoteControlAtStartup`. |
| A phone-spawned session gets real auto mode | Claude Code has a distinct headless classifier path. If auto degrades without a TTY, `claude_code_rc_permission_mode: default` is the fallback — answering prompts remotely is what Remote Control is for. |

## Capacity bounds sessions, not memory

`claude_code_rc_capacity` bounds session *count*. The memory belongs to what a session spawns, and
nothing about a session's size follows from there being ten of them. A cgroup holding a few live
sessions can run to hundreds of processes and exhaust the system's swap. The cgroup then stalls in
reclaim and remote control is unreachable while the unit reads `active (running)`.

`MemoryHigh` does not prevent that, because it throttles rather than caps: the cgroup keeps
allocating into swap past the threshold. A throttled cgroup's anon pages go to swap, so an
unbounded `memory.swap.max` leaves the throttle with no ceiling. `claude_code_rc_memory_swap_max`
is the ceiling.

**Why the swap cap is not 0.** With no swap outlet nothing reclaims the cgroup's anon pages, so
idle sessions hold RAM and the fleet reaches its hard limit sooner. The cap turns the loss of the
whole box's swap into a bounded share plus harder reclaim throttling. It does not make the cgroup
safe.

## The pytest worker cap

Each pytest run starts at most `claude_code_rc_pytest_workers` workers, 4 on both hosts, through
`PYTEST_XDIST_AUTO_NUM_WORKERS`. It caps one run's fan-out, not the number of runs. An explicit
`-n` above the cap drops to the cap (`tests/xdist_width.py`). A run that needs more raises the
variable for itself. The value reaches sessions by four routes, so change them together: the
`claude rc` unit, `pytest-fanout-cap.conf.j2` for every user manager, `sshd-pytest-cap.conf.j2`
for every ssh session, and the chezmoi repo's `~/.claude/settings.json`.

## The login-session scope

A session started with `claude agents` from an interactive shell lands in
`user.slice/user-<uid>.slice/session-<n>.scope`. That scope reads none of the unit's
environment, `MemoryHigh=` or `MemorySwapMax=` lines and, depending on how the shell was
reached, may not load `~/.claude/settings.json` either. The uid in the scope path is the uid
`claude_code_login_uids` lists, and `claude_code_login_uid` defaults to 1000.

The two artifacts that close it differ in timing. The slice drop-in applies live to an
already-running session on `daemon-reload`, while the `environment.d` file only takes effect at the
*next* login.

## Why the fleet bound lives on `user.slice`

A cap on each of two sibling cgroups under different parents bounds only their sum, so the unit
sits in `user.slice` and one cap covers both.

**`user-<uid>.slice` cannot be reparented, and that is what picked the shape.** A slice's parent is
its *name*: systemd.slice(5) says "The name of the slice encodes the location in the tree," and for
a slice unit `Slice=` accepts "the only accepted value ... the parent slice." `systemd-logind`
creates the slice under that name, so nothing in the role can move it. The unit the role *does*
control is the one that moves instead.

**Nesting the `claude rc` unit inside `user-<uid>.slice` would also share a parent, and is
unsafe.** That slice is `StopWhenUnneeded=yes`
(`/usr/lib/systemd/system/user-.slice.d/10-defaults.conf`), and a unit with `Slice=` gains an
implicit `Requires=` on its slice (systemd.resource-control(5)). A host without linger would stop
the slice at the last logout and the Remote Control host with it, and `Restart=always` does not
bring back a dependency-stopped unit. `user.slice` measures `StopWhenUnneeded=no`.

**A system service in a user-tree slice is systemd's own pattern**, not a workaround: `user@.service`
and `user-runtime-dir@.service` both ship `Slice=user-%i.slice`, and systemd.special(7) describes
`user.slice` as holding "all user processes and services started on behalf of the user," which is
what this unit is: a per-user install that runs as `sys_user`, with that user's `HOME` and
OAuth token.

**`memory.high` counts page cache**, so the fleet touches this bound during an ordinary multi-agent
pytest fan-out and reclaims cache. The derivation lives in `defaults/main.yml` beside
`claude_code_fleet_memory_high`, and daniel-server's lives in its host_vars. Re-derive it there,
not from this page.

### The hard limit on daniel-box

`claude_code_fleet_memory_max` sets `MemoryMax=14G` on daniel-box's `user.slice`. The kernel ran
out of memory on that host before the fleet reached a soft bound, so the fleet has a hard one.

- **A kill takes one process.** `memory.oom.group` is 0, so the kernel picks the largest process
  and not the slice. The other sessions keep running. Login scopes and `user@1000.service` run
  with `OOMPolicy=continue`, and the phone unit sets it.
- **14 GiB fits only with `/tmp` on disk.** Files on a tmpfs count toward the limit, and a kill
  does not free them. Both hosts keep `/tmp` on disk (`hosts/components/tmp-on-disk/`).
- **The victim is usually a test run or a type check, but it can be a session.**

### The fleet cap and the 8 GiB `MemAvailable` floor

The operator's floor is 8 GiB of `MemAvailable`. Neither cap holds it when the fleet's memory is
anon, so the floor is a typical-day floor. Fleet memory past `MemTotal - homelab - 8 GiB` breaks
it.

- **`MemAvailable` is close to `MemTotal` minus each plane's anon and kernel memory.** The planes
  are `user.slice` (the fleet), `kubepods.slice` and `system.slice`. Page cache counts as
  available.
- **A file on a tmpfs does not count as available.** A tmpfs holds its files in shared memory,
  and they leave RAM only through swap. A git worktree with its own `.venv` in a tmpfs costs
  about 0.65 GiB, because uv hardlinks a venv from its cache only within one filesystem.
- **`memory.high` bounds anon, file and kernel together.** So the worst-case floor is
  `MemTotal - homelab (anon + kernel) - cap`, and it is near zero or below on both hosts.
- **A cap that held 8 GiB of all-anon fleet memory would be too low for an ordinary busy day.**
  It is about 7 GiB on daniel-box and 14 GiB on daniel-server.

The `HostMemoryAvailableLow` alert checks the floor on daniel-server alone: it warns when
`node_memory_MemAvailable_bytes` stays under 8 GiB for 10 minutes. daniel-box has no such alert,
because a busy day breaks the floor there with nothing to act on. Neither host runs systemd-oomd.

`claude-cgroup-metrics.sh` writes `claude_host_plane_memory_bytes{plane, kind}` for each plane,
with `kind` one of `anon`, `file`, `kernel` and `swap`. cAdvisor reports `kubepods.slice` but never
`system.slice`, where k3s runs, so this family is the only source for the `system` plane. It is a
separate family from `claude_cgroup_*` because the `ClaudeCgroup*` rules select that prefix with no
`cgroup` filter, and a homelab plane in it would page as the fleet.

### Protecting the homelab plane with `MemoryLow`

Each node's package ships a `MemoryLow=` drop-in for `kubepods.slice`, `system.slice` and the k3s
unit (`k3s.service` on daniel-box, `k3s-agent.service` on daniel-server). The k3s-node component
holds their templates. The kernel reclaims a cgroup below its `memory.low` only after it has reclaimed
every unprotected cgroup. `user.slice` sets no `memory.low`, so under pressure the fleet's pages
go first. Each value is the plane's 14-day peak of anon plus kernel memory, rounded up to 0.5 GiB.
A larger value would also protect page cache that the fleet needs more.

| Cgroup | daniel-box | daniel-server | Measured peak (box / server) |
|---|---|---|---|
| `kubepods.slice` | 10G | 8G | cAdvisor `rss` 9.2 + kernel 0.8 / 7.3 + 0.4 GiB |
| the k3s unit | 2560M | 1G | cAdvisor `rss` 2.2 / 0.76 GiB |
| `system.slice` | 3G | 1536M | the k3s value + the other units' steady 0.5 / 0.25 GiB |

`k3s_kubepods_memory_low` in `hosts/components/k3s-node/defaults/main.yml` holds daniel-box's
derivation. daniel-server's values are in its host_vars.

- **The k3s unit has its own claim.** cgroup2 is mounted with `memory_recursiveprot` on both
  hosts. Under that option a parent's protection is shared among the children that claim none, in
  proportion to their usage. Without its own claim, k3s would share `system.slice`'s 3G with its
  siblings. A child's effective protection never exceeds its parent's, so `system.slice` stays at
  or above the k3s value.
- **kubelet resets `kubepods.slice` at each start.** It runs set-property with `MemoryLow=0` and
  `MemoryMin=0`, which systemd writes to `/run/systemd/transient/kubepods.slice.d/50-*.conf`. The
  homelab drop-in is `60-homelab-memory-low.conf`, which sorts later, so it wins at every
  `daemon-reload`. `homelab-kubepods-memory-low.path` watches kubelet's `50-MemoryLow.conf` and
  runs that reload. The reload is deliberately not set-property, which would rewrite the watched
  file and trigger itself.
- **No `MemoryMin=`.** A hard floor on the homelab plane turns fleet pressure that reclaim cannot
  absorb into a global OOM.
- **`MemoryLow` does not guarantee the 8 GiB floor.** It decides which cgroup gives up pages
  first and creates no `MemAvailable`. It does not steer the OOM killer either.

To verify a deploy, read the configured value and the kernel's value. Read
`kubepods.slice` again after the next k3s start, which is when kubelet resets it:

```bash
systemctl is-active homelab-kubepods-memory-low.path
systemctl show -p MemoryLow -p DropInPaths kubepods.slice system.slice
systemctl show -p MemoryLow k3s.service   # k3s-agent.service on daniel-server
cat /sys/fs/cgroup/kubepods.slice/memory.low /sys/fs/cgroup/system.slice/memory.low
```

### The OOM killer's victim

Every fleet process runs at `oom_score_adj` 1000, the kernel's maximum, so a global OOM picks
a fleet process before a pod. `claude_code_fleet_oom_score_adjust` in the component's
`defaults/main.yml` holds the value. `OOMScoreAdjust=` is an exec option that a slice drop-in
cannot carry, so the value reaches the fleet by four paths:

- `homelab-claude-rc.service` sets `OOMScoreAdjust=`, and the sessions it starts inherit it.
- A drop-in on `user@<uid>.service` sets the user manager's value for the agent's uid 900 and
  the operator's uid 1000. Its units, among them every fan-out batch `systemd-run --user`
  starts, inherit it. uid 1000 gets it on daniel-box too: its login caps leave
  `user-1000.slice`, but fan-out and background jobs still run there as uid 1000.
- The agent's login profile writes the value to `/proc/self/oom_score_adj`, because an ssh
  login inherits sshd's 0. Raising the value needs no privilege.
- The component's `lines:` block in `/etc/zsh/zshenv` writes the same value for every zsh the
  operator starts. The operator is the only zsh user on either host, and the operator's own
  profile belongs to the dotfiles repo. zsh reads `zshenv` for a command passed to
  `ssh host cmd` too. The desktop app starts its remote server that way. Only a login shell
  reads `zprofile`, so a block there left every desktop session at sshd's 0. The component
  declares a comment-only block in `zprofile`, because the lines arm never removes the block
  the hosts already hold.

The bias is small. The kernel's badness score adds `adj * totalpages / 1000` to a process's
RSS, so 1000 against a burstable pod's 999 is worth about 30 MiB on these hosts. A pod
process with a far larger RSS than any fleet process can still be the victim.

Each value takes effect at the next start of what carries it. Reconcile restarts neither unit
nor any user manager, so read the live value after the next reboot. To check, run
`systemctl show -p MainPID homelab-claude-rc.service user@900.service`, then read
`/proc/<pid>/oom_score_adj` for each process ID it prints. A desktop session takes the value
when the app's remote server next starts.

### What keeps k3s from exiting

k3s exits when one of its components loses a leader lease, which happens when the host stalls on
memory. CPU is not needed for that. The OOM score decides which process dies, and it does not keep
k3s in memory. Three settings do, together with the hard limit above:

- **`k3s.service` on daniel-box gets no swap.** The k3s-server component ships `MemorySwapMax=0`
  in `60-homelab-memory-swap-max.conf`, from `k3s_memory_swap_max`. k3s-agent does not ship it.
  k3s's anon stays in RAM, and its file pages stay reclaimable.
- **Every lease has a 45 s renew deadline and a 60 s lease.** `k3s_leader_election_args` covers
  kube-controller-manager, kube-scheduler and the cloud-controller-manager. k3s's own two leases,
  `k3s` and `k3s-etcd`, take the same values from `CATTLE_ELECTION_LEASE_DURATION`,
  `CATTLE_ELECTION_RENEW_DEADLINE` and `CATTLE_ELECTION_RETRY_PERIOD` in `50-homelab.conf`. A
  stall shorter than 45 s does not exit k3s.
- **Fan-out placement holds the floor on daniel-box**, described below.

A lost lease shows as `leaderelection lost` in the k3s log at error level, with no fatal line for
the three components. A crash leaves the lease held, so the restarted component waits up to 60 s
before it leads again. `memory peak` in systemd's exit line is the cgroup's lifetime peak, not the
run's, because the containerd shims keep the cgroup alive across restarts.

To verify the swap cap, read the unit's value and the kernel's:

```bash
systemctl show -p MemorySwapMax k3s.service
cat /sys/fs/cgroup/system.slice/k3s.service/memory.swap.max
```

To check the supervisor's timings after the next restart window, read the unit with `unitq`.
`systemctl show -p Environment` prints the unit's secrets too, and a session's hook refuses it.

```bash
unitq cat k3s.service | grep CATTLE_ELECTION
```

To see whether k3s has restarted under load, read:

```bash
systemctl show -p NRestarts k3s.service
```

To compare a stall with an earlier one, run each read over the 40 minutes before it. The first
counts the minutes of full memory pressure over 0.1; `@` takes the anchor as a Unix time:

```bash
uv run python scripts/diagnostics/probe.py metric \
  'count_over_time((rate(node_pressure_memory_stalled_seconds_total{instance="daniel-box"}[2m]) > 0.1)[40m:1m] @ 1796910000)'
uv run python scripts/diagnostics/probe.py metric \
  'min_over_time(node_memory_MemAvailable_bytes{instance="daniel-box"}[40m] @ 1796910000) / 2^30'
```

### Fan-out placement holds the floor on daniel-box

The cgroup caps do not see host-wide `MemAvailable`, so fan-out placement holds the floor on
daniel-box.

- **`scripts/dev/fanout_lib/placement.py:headroom` reads `MemAvailable` on daniel-box.** It admits
  a batch only if at least 8 GiB would remain after the batch's 2 GiB reservation. Each batch
  placed in the same run spends another reservation against the floor.
  `MEMAVAILABLE_FLOOR_BYTES` carries the `DECIDED` marker.
- **The read is the placement read's seventh line.** It rides the same ssh connection as the
  cgroup reads, once per placement decision. An unreadable `MemAvailable` refuses daniel-box.
- **daniel-server keeps the cgroup rule alone.** It runs no control plane.
- **Placement does not read interactive sessions' future growth.** App sessions can push
  `MemAvailable` below the floor, which the operator accepts.

### Two test slots on daniel-box

The operator ruled on 2026-12-22 that daniel-box runs at most two heavy checks at once, and the
second only while `MemAvailable` is at least 8 GiB. `scripts/lib/run_slots.py` owns the rule.

- **Every pytest run of this repo takes a slot**, through the `tests/slot_gate.py` plugin. So does
  a type check of the whole project, which peaked at 3.1 GiB. A check of fewer files takes one
  when they are more than `scripts/dev/type_check.py:SLOT_FREE_FILES`. The `pyright` commit hook
  checks only the files the commit changes. Sessions, hooks, batches and the crons share the
  slots.
- **A run over the bound waits.** It prints who holds the slots, and pytest repeats the length of
  the wait in its last lines. prek hides a hook's output, so a hook's wait is also printed on the
  stderr of its `git commit`.
- **Runs get their slots in the order they came.** The first in line polls the slots, and the
  kernel queues the others behind its lock (`scripts/lib/run_slots.py:QUEUE_NAME`). A waiter that
  dies leaves the line. One that is suspended, such as with Ctrl-Z, holds up those behind it.
- **A stuck run ends.** Each process of a run that holds a slot may use two hours of CPU time
  (`scripts/lib/run_slots.py:CPU_LIMIT_S`). The kernel then ends it with `SIGXCPU`, and the slot
  opens when the run exits.
- **The first slot never waits on memory**, so the queue drains even while memory is short.
- **A replay of four days of session calls put the wait between two bounds.** With two
  unconditional slots, 3-9% of calls waited, 123 s at most. With one, 27-42% waited, 1,357 s at
  most. The replay left out background calls and the crons, so a wait can be longer than that.

`block-footguns` refuses a typed `pyright` that names no file, and prints the `run_slot.py` form.
A checkout older than the line takes a slot out of turn, and one older than the gate takes none. `claude code-review eval run` checks out old PRs, so
run it on daniel-server. Nothing refuses it on daniel-box, because it is Claude Code's own command.

To see who holds the slots:

```bash
uv run python scripts/dev/run_slot.py --status
```

## The fleet's CPU weight

The fleet's slice drop-in also sets `CPUWeight=` from `claude_code_fleet_cpu_weight`. At the root
cgroup, `user.slice` competes with `system.slice`, where k3s runs, and `kubepods.slice`, which
kubelet weights at 625 on daniel-box's 16 cores. Without the weights, a dozen sessions' pytest
runs saturate the CPU, etcd slows down and k3s loses its leader lease.

- **A drop-in on `user-1000.slice` would miss part of the fleet.** `homelab-claude-rc.service`
  sits directly under `user.slice`, beside the login slices.
- **A weight on `k3s.service` alone ranks k3s only inside `system.slice`.** The k3s components
  set one too (`k3s_cpu_weight`), because units such as the docs-refresh run, with its
  docs build, are `system.slice` siblings of k3s.
- **A weight on `k3s.service` does not rank `system.slice` against the pods.** At systemd's
  default of 100, busy pods outweighed the slice that holds etcd and the controllers about six
  to one. Both k3s components
  therefore set `system.slice`'s own weight, `k3s_system_slice_cpu_weight`, above kubelet's
  `kubepods.slice` weight on either node.
- **A weight divides CPU only under contention.** An idle box still gives the fleet every core,
  which is why neither drop-in sets `CPUQuota=`.

To verify a weight deploy, read the kernel's value, not only the unit's:

```bash
systemctl show -p CPUWeight user.slice system.slice k3s.service
cat /sys/fs/cgroup/user.slice/cpu.weight /sys/fs/cgroup/system.slice/cpu.weight \
    /sys/fs/cgroup/system.slice/k3s.service/cpu.weight
```

## Verifying a caps deploy from `cgroupfs`

The parent drop-in applies live on `daemon-reload`, so it lands on already-running login sessions.
The `Slice=` line does not migrate a running unit — it takes effect at the next start, so the deploy
that changes it restarts the `claude rc` host and drops the sessions it spawned. Verify from
`cgroupfs` rather than from `systemctl show`, which reports the configured slice before the restart
has moved the processes:

```bash
systemctl show -p Slice -p MemoryHigh -p MemoryMax -p MemorySwapMax -p OOMPolicy homelab-claude-rc.service user.slice user-1000.slice
cat /sys/fs/cgroup/user.slice/memory.high /sys/fs/cgroup/user.slice/memory.swap.max
ls -d /sys/fs/cgroup/user.slice/homelab-claude-rc.service
```

## The webhook stays out of the unit body

systemd serves unit content over the system bus. `systemctl show homelab-claude-rc-alert -p ExecStart`
prints an interpolated Discord webhook to any local user with no sudo, while `cat` on the file is
`Permission denied`, so a `0600` mode protects nothing. The alert unit therefore reads the webhook
through an `EnvironmentFile=`.

## Each alert `curl` retries

Each alert `curl` carries `--retry 5 --retry-delay 10 --retry-all-errors`, because a unit that
sends its page once loses the page to a transient network fault. Plain `--retry` is not enough:
with curl 8.5 it retries a failed lookup but not a refused connection, and a fault at the moment of
a failure can produce either. systemd labels any exit 6 `NOTCONFIGURED`, which hides a resolve
failure. The cost is that a dead webhook (HTTP 404) retries for about a minute before the unit
fails, and a oneshot unit has no start timeout (`TimeoutStartUSec=infinity`), so the retries
cannot be cut short.

## What sees an expired login

The login can be dead when the host starts, or it can die while the host is registered. The crash
alert covers the first case, and nothing covers the second.

**A login that is dead at start pages through `OnFailure=`.** With no credentials, `claude rc`
exits 1 at once:

```text
Error: You must be logged in to use Remote Control.

Remote Control is only available with claude.ai subscriptions. Run `claude auth login` to sign in with your claude.ai account.
exit=1
```

`Restart=always` starts the host again ten seconds later, and each exit starts the alert. The alert
pages once and then skips for 360 minutes after each delivered page, so a loop that lasts days
pages four times a day. A second, separate crash inside that window is not paged, and the page text
says so. A start limit on the host is the rejected alternative: it leaves the host `failed`, and
the weekly `try-restart` never starts a failed unit. A token that is present but refused takes the
same path. That is read from Claude Code's bundle, not observed.

**A login that dies while the host is registered pages nothing.** The bridge polls for work with an
environment secret, not with the OAuth token. Phone sessions fail at once, but the host keeps
polling until the secret expires. Only then does it register again, take the 401 and start the loop
above. The secret's lifetime is unmeasured. The weekly `try-restart` caps the wait at a week,
because a restart registers again.

Do not build a check on any of these signals:

- `~/.claude/daemon.log` belongs to the background supervisor, and the systemd-hosted host does not
  write it.
- `~/.claude/daemon-auth-status.json` is sticky: the supervisor writes `auth_required` when a
  refresh fails and never rewrites the file.
- `claude auth status` reports `loggedIn: true` when a token is present. It does not ask the server
  whether the token works.
- `claudeAiOauth.expiresAt` in `.credentials.json` lapses on a healthy idle host.

Three changes would close the gap, and each has a cost the operator has to accept:

- `--verbose` on the unit puts the renewal failure in the journal for a check to match. It detects
  only at the renewal, and measuring it needs a host restart, which drops live phone sessions.
- A daily `try-restart` instead of a weekly one makes a dead login loop within a day. It also drops
  live phone sessions every day.
- An authenticated probe as the agent user detects a dead login within one run. Every form found
  spends inference (`claude -p`) or reads `.credentials.json` outside Claude Code's own locking.

## Why the weekly restart uses `try-restart`, not `RuntimeMaxSec=`

`homelab-claude-rc-restart.timer` exists to pick up the binary Claude Code updates in the background,
which a long-lived process does not reread on its own. `RuntimeMaxSec=` looked like the natural
mechanism for that: restart the unit automatically once it has run long enough. systemd records a
`RuntimeMaxSec=` expiry as a unit failure, though, so that mechanism would page the crash alert
every week for a planned restart. `try-restart` avoids that failure, and it avoids the other risk
a plain `restart` carries: starting a host that `claude_code_rc_enabled` deliberately keeps
stopped.

## The background-shell pressure reaper

Claude Code registers `process.on("memoryPressure", ...)` and kills every running backgrounded Bash
task with the reason `memory_pressure`, surfacing as "stopped because the system is running low on
memory." The handler reads no threshold — it is a pass-through on Node's event, and Node derives that
event from the **cgroup**, so `free -m` on the host measures the wrong scope and reads clean. The
kill arrives as a task notification rather than an error in the log file, so a
`land.sh --arm-merge` reaped between the arm and the CI wait leaves the PR merged and undeployed
with the session reading clean. `claude_code_rc_disable_bg_shell_pressure_reap` turns the reaper
off for that reason.

## Why it works this way

- **2026-11-18.** Sessions' test runs saturated daniel-box's CPU, and k3s exited three times. The
  CPU weights date from then.
- **2026-11-25 to 2026-12-03.** k3s exited repeatedly while the fleet's swap was full and the
  fleet's `MemoryHigh` never acted. The kernel swapped k3s out instead. That led to the OOM bias,
  the longer leases, no swap for k3s, and the longer timings for k3s's own leases.
- **2026-12-04.** The operator put the floor in fan-out placement. A lower fleet cap would stall
  interactive sessions, and `MemoryMin` risks a global OOM.
- **2026-12-10.** A three-minute stall as deep as the worst earlier one passed with every lease
  kept.
- **2026-12-22.** At most two heavy checks run at once on daniel-box.
- **No systemd-oomd.** It kills a whole cgroup, and every desktop session shares one login scope,
  so one kill would end them all.
- **2026-12-23.** The operator set the 14 GiB hard limit, after the kernel killed a process on
  daniel-box 20 times on 5 days while the fleet stayed under its 20 GiB soft bound.
