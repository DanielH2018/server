---
id: "0026"
title: One Alert System
status: Accepted
date: 2026-10-24
governs: []
---

# One Alert System

Every check pages through Prometheus and Alertmanager, and Uptime Kuma is retired. This is in force
today.

## Status

Accepted on 2026-10-24. [Each Host Has Its Own
Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md) changed part of it.

## What changed since

- **The host check timers have other names.** This record kept the eight `kuma-check-*` timers. Each
  check is instead a host component whose units carry the `homelab-` prefix, and the down markers
  live under `/var/lib/homelab/check/`.
- **No inhibit holds a row behind a bridge gate.** This record made the gates `inhibit_rules`. The
  bridge skips such a row and records it as up, so the gate's own rule is the one page.

## Context

At the time, two systems paged. Alertmanager carried some rules. Uptime Kuma carried one tile per
check, and the bridge's checks and about 37 other producers pushed a verdict to each tile through a
token-keyed URL.

The [target architecture](../archive/design.md) traces the monitoring failures to three faults that
Kuma causes:

- The Kuma database drifts from git.
- Verdicts travel by token-keyed push into a second system that holds state. One count found 602
  rejected pushes and 35 false DOWNs.
- Each check needs its own plumbing.

Deleting all 107 Kuma monitors and keeping the tool did not help: the faults returned. The
`uptime-kuma` role was 3,655 lines, with four images, two claims and 78 push-token secrets.

Much of `monitor-bridge` duplicates Alertmanager built-ins. Its gates are `inhibit_rules`, its
startup grace and the streaks of the rows that read Prometheus are `for:` and `keep_firing_for:`,
and its resend interval is `repeat_interval`.

## Decision

Every check pages through Alertmanager, and Uptime Kuma is retired.

- **Rules live in git.** `promtool test rules` and pint test them. Alertmanager sends every page to
  Discord, and sends each critical to email as well. A `Watchdog` rule always fires to
  Healthchecks.io, so an Alertmanager outage pages off-site. No alert goes through Home Assistant.
  `k8s/roles/observability/templates/config/alertmanager.yml.j2` defines the receivers and their
  routes.
- **Producers follow one recipe each.** A check that reads Prometheus becomes a rule. A check that
  reads Loki becomes a LogQL rule on the `loki-homelab` ruler. A host producer writes a
  node_exporter textfile metric. An ingress probe becomes a `blackbox_exporter` module. A CronJob
  producer is read through kube-state-metrics. A check that only the bridge can read stays in the
  bridge, which is an exporter on `/metrics`.
- **The readers switch.** `probe.py health <tag>` reads firing alerts from Alertmanager's side,
  `probe.py monitors` lists `ALERTS`, and homepage shows the same alerts.
- **Kuma is deleted.** That covers the `uptime-kuma` role, AutoKuma, `probe.py kuma-drift`, the push
  path and the push-token secrets.
- **The exit test is functional.** No template, task, inventory key, script or skill reads Kuma, and
  no push-token secret remains.

## Alternatives not taken

- **A Home Assistant mobile receiver.** The operator ruled on 2026-12-22 against building one. Home
  Assistant runs on the cluster it would report on, so it adds little when the cluster itself has a
  problem. The notifications that Home Assistant's own automations push to the phone are separate
  from this alert plane.
- **`Gatus`.** It removes the database drift and keeps the other two faults.
- **Harden Kuma.** It guards against the database drift and nothing else.
- **A CronJob that exits non-zero on a bad verdict**, so that kube-state-metrics' failure series
  carry it with no ConfigMap. The readers exit 0 on a bad verdict on purpose, and configarr's gate
  Job would hold a revision on a failing sync. The CronJob recipe reports a verdict through a
  ConfigMap and exports metadata only.
- **A `Pushgateway` or a hostPath textfile for those verdicts.** The operator's ruling rejects both.
  A hostPath would also pin the pods to daniel-box and need a root-owned directory.
- **Annotating the CronJob or its Jobs to carry a verdict.** A `patch` grant on CronJobs lets the
  reader rewrite its own image, and `resourceNames` cannot list the Jobs' generated names.
- **A fixture tag in a scratch namespace for the health-gate drill.** `probe.py health` renders the
  tag's role, and a scratch tag has no role. It would also need the soak to exclude a `drill` label,
  which was ruled out. The drill uses littlelink.

## Consequences

- **Kuma's history is gone.** Restoring Kuma means new tokens, which is a rebuild and not a revert.
- **Alertmanager is the only pager.** The `Watchdog` to Healthchecks.io path covers its outage.
- **A health gate that reads alerts fails closed.** After a Prometheus restart, a long-firing alert
  with a short `for:` can read as new, so the gate fails on it and names the alert.
- **The bridge shrinks by about half and stays.** It keeps the checks that only it can read, under a
  size cap, and its tests shrink with it.
- **An alert that has a runbook links it.** An alert whose description cites a `docs/` page also
  sets `runbook_url` to that page on the docs site, and
  `k8s/roles/observability/files/alertmanager/homelab.tmpl` prints it as the notification's
  `Runbook:` line, so a reader on a phone can open it.
- **To reverse,** write a superseding record and rebuild Kuma.

## Governs

No `# DECIDED:` marker references this record.
