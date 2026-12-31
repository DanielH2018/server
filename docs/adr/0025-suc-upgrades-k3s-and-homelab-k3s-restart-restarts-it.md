---
id: "0025"
title: How k3s Is Upgraded and Restarted
status: Accepted
date: 2026-10-24
governs: []
---

# How k3s Is Upgraded and Restarted

system-upgrade-controller (SUC) upgrades k3s, unattended and behind health gates. A changed k3s
setting goes live at the next start, which the Sunday reboot brings. This is in force today.
`k8s/roles/system-upgrade/CLAUDE.md` holds the rules for editing the role.

## Status

Accepted on 2026-10-24. Amended on 2026-12-31: a job named `homelab-k3s-restart` used to restart
k3s on a weekday when a setting had changed, and it is gone.

## Context

Before this record, every k3s change was applied by hand. That was deliberate: a restart of the
control plane takes down Pi-hole and Traefik, which sit behind the server.

The rule had two costs. Each bump of `k3s_version` paged the operator six hours later to run the
upgrade by hand. About 56 of the 74 line edits to the role's 12 most-edited settings were cluster
configuration, which shipped only through the same hand run.

The [target architecture](../archive/design.md) had already chosen SUC to upgrade k3s and
[Flux](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) to deploy. This record does not
decide whether to use SUC. It records the operator's approval to reverse the "nothing automated"
rule, and the limits under which that is safe.

## Decision

SUC upgrades k3s, unattended and only behind a gate. Nothing restarts k3s for a changed setting
alone.

- **Upgrades.** A Flux-owned role, `system-upgrade`, ships SUC and two Plans, `k3s-server` and
  `k3s-agent`. The pin `k3s_version` lives in that role, so a bump deploys like any other change.
  SUC upgrades the server first, because Kubernetes forbids a kubelet newer than its API server. The
  Plans neither cordon nor drain, which matches the runbook.
- **daniel-pi5.** A third Plan, `k3s-pi`, upgrades daniel-pi5 after the other two. The Pi may be off
  at any time, so nothing waits for it. The Plan is a role and a Flux tag of its own, which
  has no health expressions, no verify Job covers the Pi, and `k3s_gates.py:check_suc_idle` leaves its Job
  out. The Job has no deadline, because SUC does not run a failed Job again. A Pi that comes back
  therefore finds its Job waiting. The Job's own script checks the node, its disk, the server's
  version and the new binary's sum, so the Pi needs no `k3s-gates` component.
- **Gates.** One stdlib script, `hosts/lib/k3s_gates.py`, runs in each Plan's `prepare` container
  and refuses on a read error, a missing member or an empty list. It checks Longhorn volume health
  and in-progress backups, node readiness, the CoreDNS rollout and a
  recent server restart. A refusal that outlasts the Job deadline is a `JobFailed`, which holds
  promotion and pages.
- **Configuration.** Each host package ships the k3s flags as a `config.yaml.d` drop-in and marks
  the k3s unit `windowed`, so reconcile never restarts it. A change goes live at the next start: the
  Sunday reboot, a SUC upgrade, or a restart by hand. For an urgent setting, the operator restarts
  k3s after `k3s_gates.py host` passes ([the k3s upgrade
  runbook](../recovery/upgrades/k3s-upgrade.md#apply-a-k3s-setting-before-sunday)).
- **Pause.** Three settings stop the automation, and *Pause and resume* in [the k3s upgrade
  runbook](../recovery/upgrades/k3s-upgrade.md) gives the commands:
    - a node label pauses SUC on that node at once;
    - `system_upgrade_nodes: []` pauses it on every node, through git;
    - masking `homelab-updater.timer` pauses every package change on one host.
- **Contract.** `k8s/roles/system-upgrade/CLAUDE.md` carries the *Autonomous-role contract*: scope,
  arming, abort valves, required evidence and the next-run review.

## Alternatives not taken

These were rejected.

- **A job that restarts k3s on a weekday when a setting changed.** It ran from 2026-10 to 2026-12-31.
  In its last four weeks it brought one setting live, one day early, and once restarted the
  cluster for nothing. The two agent nodes already waited for Sunday.

- **Run the gate as a merge-time rule in `land_lib/policy.py`.** Such a rule would be inert for the
  PRs that carry k3s bumps, and it would gate the merge, not the apply. The gate runs in `prepare`,
  whichever path merged the PR.
- **Make the agent's `prepare` fail fast while the server upgrades.** SUC starts both Jobs when the
  Plans resolve, and three failed pods end in `JobFailed` within minutes. The agent waits for the
  server Plan and for Longhorn instead.
- **Cordon and drain before an upgrade.** The runbook does neither, and a failed Job would leave the
  node cordoned.
- **Rehearse in k3d.** In a k3d node the k3s process is the container's entrypoint, so a binary
  replacement never takes the path a real node takes. The rehearsal uses a throwaway k3s guest on
  daniel-server, a systemd host like daniel-box.
- **Upgrade daniel-pi5 by hand.** This was the rule until 2026-12-29, because a Pi in the first two
  Plans would hold back every k3s upgrade while it was off.
- **Read a Flux status as the evidence for a selector-only change.** Such a change keeps the Plan's
  version and hash, so Flux can read Current before any Job exists. The evidence is the node's
  `plan.upgrade.cattle.io/<plan>` label.

## Consequences

- **A control-plane restart takes DNS and ingress down.** The window holds config restarts to a
  weekday slot between health-cron fires, and every restart passes the storage gates first. A bump
  applies when promotion applies it, so the operator lands a bump in a quiet slot.
- **A held `system-upgrade` revision stops every later promotion.** The tag is forward-only, so
  promotion never lowers a Plan below a version a node runs. The price is that the operator clears
  the hold by hand after fixing the cause.
- **The Job installs a binary that nothing on the node checks.** `rancher/k3s-upgrade` is pulled by
  tag. A verify Job per node hashes the binary against the pinned sum. It catches a mismatch after
  the upgrade Job ran and before `last-good` moves.
- **daniel-pi5 can stay behind unseen for a day.** `K3sNodeVersionSkew` reports it after 24 hours,
  and the other two nodes after 2.
- **A rehearsal is not production.** The rehearsal guest runs the server Plan without `prepare`, on
  one node with no Longhorn. The gates rest on their fixtures and on a parity test against the
  runbook's own predicates.
- **To reverse,** write a superseding ADR, set `system_upgrade_nodes: []`, and revert the PRs that
  built this, newest first. Do not revert the ones that moved k3s's config files into the host
  packages, because that deletes files that k3s's flags name. Every k3s change is then a hand apply
  again.

## Governs

No `# DECIDED:` marker references this record.
