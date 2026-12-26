# How the Lab Fits Together

The target-architecture migration ran from 2026-10-11 to 2026-11-12. It replaced the GitOps
deployer, Uptime Kuma and the Ansible-era plays with three planes that each have one write path from git.
This page says what runs at the end of it and where each part is documented. The plans that
sequenced the work describe how the lab got here, not how it runs. [The plans](#the-plans)
below says where they are.

## The cluster: Flux applies a promoted artifact

CI renders every k8s manifest with `homelab-render` and publishes the result as an OCI
artifact. A `promote` workflow moves the tag that Flux follows. Flux applies the artifact
server-side, with prune and wait. No other path applies a k8s workload,
and a bad change reverts through `promote` or holds through the `DEPLOY_HOLD` repository
variable.

- Decision: [Flux Deploys the Cluster](../0020-flux-applies-the-cluster-from-a-promoted-artifact.md).
- The renderer and the Jinja subset it supports:
  [A Limited Jinja for Templates](../0028-the-renderer-supports-a-closed-jinja-subset.md) and
  [the render contract](../../deploy/homelab-render.md).
- The cluster's own SOPS file and age key:
  [The Cluster Decrypts Its Own Secrets](../0022-the-cluster-decrypts-its-own-file-with-its-own-key.md).
- How a change reaches the cluster: [Flux deploy plane](../../deploy/flux-deploy-plane.md),
  [Deploying](../../deploy/deploying.md) and [Landing](../../deploy/landing/landing.md).

## Monitoring: one alert plane on Prometheus and Alertmanager

Every check pages through Alertmanager, and Uptime Kuma is retired. Alert rules live in git
and are tested by `promtool test rules` and pint. A host producer writes a `node_exporter`
textfile metric, `blackbox_exporter` runs the ingress probes, and the `loki-homelab` ruler owns
the log rules. monitor-bridge is an exporter for the checks that only it can read. A
`Watchdog` rule always fires to Healthchecks.io, so an Alertmanager outage still pages.

- Decision: [One Alert System](../0026-one-alert-plane-on-prometheus-and-alertmanager.md).
- The checks monitor-bridge still owns: [Monitor Bridge Checks](../../monitoring/observability/monitor-bridge-checks.md).
- The off-site deadman: [Healthchecks.io Missed-Run Alerts](../../monitoring/alerting/healthchecks-io-deadman.md).

## Hosts: each host is configured by its own package

No Ansible-era play remains. Each host installs a signed Debian package built for it from the repository:
`homelab-<hostname>`, with `homelab-updater` and `homelab-tools`. The LAN builder on daniel-box
builds only a master commit with a green CI verdict. `dpkg` removes a file the package stops
shipping, and the reconcilers in `homelab-reconcile` own the state `dpkg` cannot. The Pi's
Compose services ship in its own package. system-upgrade-controller upgrades k3s.

- Decision: [Each Host Has Its Own Package](../0029-each-host-is-configured-by-its-own-package-not-ansible.md).
- What the builder trusts:
  [What the Host Package Builder Trusts](../0021-the-host-package-builder-trusts-master-plus-green-ci.md).
- k3s upgrades: [How k3s Is Upgraded and Restarted](../0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md)
  and [the k3s upgrade runbook](../../recovery/upgrades/k3s-upgrade.md).
- Packages, components and bring-up: [Host Packages](../../deploy/host-packages.md) and
  [Setting Up a New Host](../../recovery/host-bring-up.md).

## Docs: facts are generated or pointed at

`docs/facts.lock` and its hash test are deleted. Facts live in generated blocks, in
`docs/reference/`, in `# DECIDED:` markers and in `--help` text. A non-blocking CI notice lists
the `CLAUDE.md` sections that cite code a PR changed.

- Decision: [Fact Checks Are a Notice on Each Change](../0023-fact-support-is-a-diff-notice.md).
- The generated pages: [Reference](../../reference/services.md) and
  [Decisions](../../reference/decisions.md).

## The plans

[The design](../../archive/design.md) says why the migration ran and in what order.
[The contracts](../../archive/contracts.md) state the interfaces the slices built
against. The slice plans have left the tree, and each rule still in force has
a live page. The git tag `archive-2026-12` holds every plan, and
[the archive index](../../archive/README.md#plans-that-left-the-tree) says how to search it.

The docs-guard slices G6 to G11 ran past the migration's end.
[One Check per Kind of Fact](../0031-each-kind-of-fact-has-one-stateless-detector.md) opened them on
2026-11-13, and G11, the last, closed on 2026-12-16.
