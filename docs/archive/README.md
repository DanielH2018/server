# Archive

Superseded planning documents kept for history — the work they describe has already shipped,
was mothballed, or has been superseded by a design that stayed live. History follows via
`git mv`; content is unedited except for cross-links updated to the new path.

A programme with more than a couple of documents gets a subdirectory named for it, and the
shared filename prefix moves onto that directory — `networkpolicy/slice5-plan.md`, not
`networkpolicy-slice5-plan.md`. The subdirectories here are `k3s-migration/`, `networkpolicy/`,
`zero-downtime/` and `docs-ui-and-adrs/`.

**DECIDED: the `slice-` prefix in `k3s-migration/` stays, against the rule above.** Those
filenames are a citation key, not decoration: manifest templates cite them by name, and a
comment change in a `.j2` re-renders the role's manifests, which fires the central
rollout-restart in `ansible/roles/k8s/manifests`. Renaming the files therefore rolls the
observability stack and qbittorrent — `claude-otel/templates/prometheus.yaml.j2`,
`claude-otel/templates/kube-state-metrics.yaml.j2` and
`qbittorrent/templates/service-wireguard.yaml.j2` are the three templates that cite them —
and moves several other roles into the deployer's changed set. Re-measure the citation
surface with `grep -rn "slice-[0-7]-" --exclude-dir=.git . | grep -v
"^./docs/archive/k3s-migration/slice-"` before contradicting this. PR #813 renamed the
`plan-N.md` files under `zero-downtime/` and `docs-ui-and-adrs/` for exactly this reason:
nothing outside `docs/` cited those.

A document belongs here once its decision lives somewhere a reader will actually find:
an ADR, a runbook, or a `# DECIDED:` marker at the line it governs. The *Decision recorded
in* column is that pointer, and an empty one means the work shipped without a decision worth
recording rather than that nobody looked.

| Moved from | Landed | Live documentation now | Decision recorded in |
|---|---|---|---|
| `k3s-migration/` (16 files) | k3s migration completed 2026-08-14 (`CLAUDE.md:4`) | repo-root `README.md`, `CLAUDE.md` | [ADR-0002](../adr/0002-k3s-over-docker-compose-for-the-cluster-nodes.md), [ADR-0013](../adr/0013-daniel-pi-stays-on-docker.md) |
| `networkpolicy/` (6 files) | slices 2–5 deployed and enforcing 2026-08-17 through 2026-08-20 | `docs/adr/background/networkpolicy-default-deny.md` | [ADR-0009](../adr/0009-networkpolicy-default-deny-ingress.md) |
| `zero-downtime/design.md` | the rollout gate shipped; uv run `probe.py health` is the gate it specified | ADR-0012; `scripts/dev/measure_rollout_gap.py` grades the claims | [ADR-0012](../adr/0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) |
| `zero-downtime/1-deploy-behaviour.md` | Task 1–2 complete, Task 3 steps 1–11 complete, per the plan's own execution-status note | ADR-0012 | [ADR-0012](../adr/0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) |
| `zero-downtime/2-pihole-redundancy.md` | Pi-hole redundancy shipped — the `pihole-2` Deployment has existed since 2026-08-16 and both it and `pihole` read 1/1 | `ansible/roles/k8s/pihole/tasks/main.yml:24-33`, which states the one unfinished item | [ADR-0012](../adr/0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) |
| `zero-downtime/3-readiness-probes.md` | readiness-probe follow-up to slice 1; slice 1 shipped, scope reduced 2026-08-16 | ADR-0012 | [ADR-0012](../adr/0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) |
| `zero-downtime/baseline.md` | the measurement it records is taken; it dated itself to the pre-gate cluster | `scripts/dev/measure_rollout_gap.py` re-measures on demand | [ADR-0012](../adr/0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) |
| `docs-ui-and-adrs/design.md` | the site is built, served and cron-refreshed | `docs/index.md` — the site itself | [ADR-0001](../adr/0001-mkdocs-site-with-generated-reference.md) |
| `docs-ui-and-adrs/1-docs-site.md` | complete — MkDocs site and generated reference pages, PR #416 | `docs/index.md` | [ADR-0001](../adr/0001-mkdocs-site-with-generated-reference.md) |
| `docs-ui-and-adrs/2-adrs-and-style.md` | Tasks 1–4 complete — ADR format, link test, 14 backfilled records, scoped Vale gate, PR #417. **Task 5 was not done**, and is extracted to `docs-ui-and-adrs/diagrams-plan.md` in this archive | `docs/adr/index.md` | [ADR-0001](../adr/0001-mkdocs-site-with-generated-reference.md) |
| `docs-ui-and-adrs/3-subsystem-docs.md` | complete — generated scripts reference, GitOps and deploy operator pages, PR #418 | `docs/deploy/deploying.md` | [ADR-0001](../adr/0001-mkdocs-site-with-generated-reference.md) |
| `host-python-314-plan.md` | complete — all 7 tasks executed and verified 2026-08-16, PR #239 (the plan's own status line) | `CLAUDE.md` → *Python & Tests* | — |
| `daniel-box-handoff.md` | historical — superseded 2026-08-14 by the k3s migration (marked in the file itself) | repo-root `README.md` | [ADR-0002](../adr/0002-k3s-over-docker-compose-for-the-cluster-nodes.md) |
| `happy-selfhost-spec.md` | mothballed 2026-07-19, no longer executable as written since 2026-08-14 (marked in the file itself) | none — abandoned, not shipped | — |
| `docs-ui-and-adrs/diagrams-plan.md` | never started — Task 5 of the docs-UI programme, extracted live and left there. The tool choice it rested on is now a record; the six implementation steps are not | none — the pipeline does not exist | [ADR-0015](../adr/0015-d2-for-hand-authored-diagrams.md) |
| `ubuntu-24.04-upgrade.md` | both hosts upgraded 2026-06-05; the file's own header says not to follow it as instructions | — | — |
| `ubuntu-26.04-upgrade-plan.md` | all three hosts ran 26.04.1 by 2026-11-22; its Docker PR landed, and its cleanup PR retired 24.04 from CI and the tree | `docs/deploy/host-packages.md` → *Upgrading a host's Ubuntu release* | — |
| `parallel-session-git-ci-design.md` | design approved for planning; the practice it describes is now documented directly | `CLAUDE.md` → *Parallel Claude Sessions* | — |
| `deploy-sh-python-port.md` | all four slices landed 2026-09-24, issue #2412 (the page's own status line) | the `scripts/deploy_tools/deploy_run.py` docstring, which points back here for the consumer contract the port kept; `docs/deploy/deploying.md` | the markers at the lines they govern in `deploy_under_locks.py` (lock order), `deploy_run.py` (the fact-cache preflight fails open) and `deploy_detach.py` (the gate's two trees) |
| `post-merge-automation.md` | slices 1–3 shipped: `await_ci.py` and `land.sh` exist, and the deployer applies broad setup- and deploy-plane changes itself | repo-root `CLAUDE.md` → *After a PR Merges*; the `land-after-merge` skill; `docs/deploy/deploying.md` | the marker in `deploy_remediation.py` that keeps the broad deploy-plane arm forward-only |
| `kopia-disaster-recovery.md` | retired 2026-08-13 and fully historical since 2026-08-14 (marked in the file itself) | `docs/recovery/longhorn-disaster-recovery.md`, its successor | [ADR-0014](../adr/0014-kopia-retired-longhorn-owns-the-b2-credentials.md) |
| `b2-api-drain-scoping.md` | built as `scripts/backup/b2_drain.py`, which was deleted on 2026-12-22 with the other B2 cost tools | `docs/deploy/deploying.md` → *Retiring a k8s service* | — |
| `self-hosted-runner-spike.md` | the #2245 spike concluded 2026-09-22 and its issue closed; no runner was built | ADR-0018 states the repository-visibility decision the verdict waited on, and this page holds the measurements behind it | [ADR-0018](../adr/0018-the-repository-stays-public-and-ci-stays-hosted.md) |
| `b2-transaction-cap-monitoring-gaps.md` | the 2026-08-02 B2 transaction-cap incident closed; B2 re-armed 2026-08-17 and no eighth event has followed | `docs/adr/background/longhorn-backup-tiering.md`, `docs/recovery/longhorn-disaster-recovery.md`, `docs/monitoring/observability/monitor-bridge-checks.md` | [ADR-0014](../adr/0014-kopia-retired-longhorn-owns-the-b2-credentials.md); the `transactions` comment in `ansible/roles/setup/k3s/defaults/main.yml` |
| `cronjob-gate-design.md` | the `k8s/cronjob-gate` role was retired 2026-10-22 (#5716), once its last callers moved to Flux | `scripts/renderer/renderer_lib/cronjob_gate.py` and the `flux_cronjob_gates` entry in each role's `defaults/main.yml` | the copy's two differences from the Ansible run are stated in each flipped role's `CLAUDE.md` |
| `gitops-deploy-plane-narrowing.md` | the tick's narrowing and apply of the deploy plane was deleted in slice D6 (D6.12, D6.15, D6.18b) | `docs/deploy/flux-deploy-plane.md`; `gitops-deployer.md` → *A deploy-plane change applies nothing on the tick*, in this archive | [ADR-0020](../adr/0020-flux-applies-the-cluster-from-a-promoted-artifact.md) |
| `anilist-integration.md` | Phase 1 shipped 2026-08-25; Phase 2 never started (the page's own status line) | `docs/services/media/jellyfin-plugins.md`; the ani-sync comment in `ansible/roles/k8s/jellyfin/defaults/main.yml`; `ansible/tests/services/test_anisync_pin_matches_server.py` | the ani-sync comment in `ansible/roles/k8s/jellyfin/defaults/main.yml`, which records why the role installs a watch-status sync rather than a rating bridge |
| `gitops-deployer.md` (from `docs/gitops-pipeline.md`) | H7.52 retired `gitops-deploy.timer` ([#7828](https://github.com/DanielH2018/server/pull/7828)); the deployer's code stays under `ansible/roles/setup/gitops_deploy/files/` until H7.53 deletes it | `docs/deploy/deploying.md`, which keeps what runs in the deployer's place; `hosts/components/checkout-sync/` | the `# DECIDED:` markers at the lines they govern in the deployer's code |
| `gitops-deploy-role.md` (from the `gitops_deploy` role's `CLAUDE.md`) | the same H7.52 retirement; H7.55 deleted the emptied role | `docs/deploy/deploying.md` | [ADR-0029](../adr/0029-each-host-is-configured-by-its-own-package-not-ansible.md) |
| `setup-role-loop-measurement.md` | the #4265 measurement for #3734, taken 2026-10-10; H7.55 deleted `ansible/initial_setup.yml` and `ansible/deploy.yml`, so the question it answers no longer arises | none — no playbook remains | — |
| `uptime-kuma-autokuma-record.md` | M6 retired Uptime Kuma; C-2b deleted the role | `docs/monitoring/observability/monitor-bridge-checks.md`; `docs/monitoring/observability/observability-dashboards.md` | [ADR-0026](../adr/0026-one-alert-plane-on-prometheus-and-alertmanager.md) |
| `alert-triggered-diagnosis.md` | the #4616 no-go was superseded on 2026-10-15, when the operator ruled that the `claude` user triages a monitor alert end to end | `docs/claude/sessions/claude-agent-user.md` → *Alert-triggered triage* | — |
| `gitops-pipeline.md` | H7.53 deleted the GitOps deployer the page described; what stays true of it moved on 2026-11-12 (#8164) | `docs/deploy/deploying.md`; `docs/deploy/landing/landing.md` → *The CI wait* | — |
| `design.md`, `contracts.md` (from `docs/target-architecture/`) | ARCHIVED on 2026-11-13 (the pages' own status lines) | [How the Lab Fits Together](../how-the-lab-fits-together.md) | [ADR-0020](../adr/0020-flux-applies-the-cluster-from-a-promoted-artifact.md), [ADR-0026](../adr/0026-one-alert-plane-on-prometheus-and-alertmanager.md), [ADR-0029](../adr/0029-each-host-is-configured-by-its-own-package-not-ansible.md) |
| `test-coverage-snapshot.md` | one coverage run at `ec7b15021` on 2026-11-14; it gates nothing | none — coverage is not part of CI | — |
| `coordinator-first-two-project-run.md` | the coordinator tree's first two-project run, 2026-11-19 to 2026-11-20 | `docs/claude/sessions/issue-claiming-and-fanout.md` | that page's *Decisions, with their dates* |
| `worktree-storage.md` | measured on 2026-11-27; it recommended no filesystem or mount change, and its one proposed fix, the alert-tools prune taking the cache lock without waiting, is in `scripts/validate/alert_tools.sh` | `docs/claude/sessions/issue-claiming-and-fanout.md` | — |
| `obsidian-vault-connector-plan.md` | slices 0 to 3 built; slice 4 (write tools) deferred by the operator's read-only ruling of 2026-11-28 | `k8s/roles/vault-mcp/CLAUDE.md` | [ADR-0043](../adr/0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md) |
| `landing-speed.md` | measured 2026-11-27 and 2026-11-28; its fixes landed (#10507, #10538, #10284, the batch limit of six) and its two open options moved into `landing-architecture-plan.md` | `docs/deploy/landing/landing-architecture.md` | the `# DECIDED:` markers at `MAX_STACKED` and `JOB_CAP` in `queue_machine.py` |
| `landing-architecture-plan.md` (from `docs/deploy/landing/landing-architecture.md`) | the design and its slices, 2026-11-27 to 2026-12-26; each slice is built, or was built and removed | `docs/deploy/landing/landing-architecture.md` | the `# DECIDED:` markers under `scripts/deploy_tools/land_lib/` |
| `claude-agent-user-delivery.md` (from `docs/claude/sessions/claude-agent-user.md`) | the agent-user slices 1 to 6 shipped; slice 7 was never built and moved to [#11280](https://github.com/DanielH2018/server/issues/11280) on 2026-12-04 | `docs/claude/sessions/claude-agent-user.md`, arranged by topic | that page's *The decision: a visible trail, not a merge gate* |
| `github-label-audit.md` (from `docs/claude/review/`) | every slice shipped, and [#11158](https://github.com/DanielH2018/server/issues/11158) deleted the last 69 retired labels | `docs/claude/sessions/issue-claiming-and-fanout.md`, which describes the register's fields and labels | — |
| `promote-failure-record.md` (from `docs/deploy/landing/`) | one count of the failed `promote` runs from 2026-11-06 to 2026-11-20; the defect it filed, [#9753](https://github.com/DanielH2018/server/issues/9753), is closed | none — it gates nothing | — |

`docs/superpowers/plans/` and `docs/superpowers/ledgers/` are **not** in this archive: that
directory is gitignored (`.gitignore:6`, see commit `eadfdd57`) and untracked, so
it does not exist in this worktree to move. `docs/superpowers/specs/` stays where it is as the
per-feature design-rationale home; the lightweight idea backlog `PLANS.md` used to hold now
files as GitHub Issues via `scripts/dev/findings.py`.

`docs/adr/background/networkpolicy-default-deny.md` stays live: its slices shipped, but the document
describes the enforced end state rather than the plan to reach it, so it reads as current
documentation and not as history.

`b2-transaction-cap-monitoring-gaps.md` held its `docs/` path longer than the rest, because
shipped code cites it by path. Comments in monitor-bridge's `files/gates.py` and
`files/bridge/config_io.py` cite it, and so do the defaults of eight k8s media roles and the
`setup/k3s` role. The monitor-bridge files feed the pod's `check-script` checksum, so
repointing them restarts monitor-bridge on its next deploy, and the eight media roles join the
deployer's changed set for a comment. That is the same trade the `slice-` decision above
records; the operator accepted it in #2821 rather than waiting for another change to those
files.

`staging-phase-c.md` is here because #2859 retired what it specced: the GitOps tick's staging
arm. `staging-cluster.md` followed it a day later — #2941 retired the cluster the arm gated,
on the operator's decision that no manual staging sessions continue. Both pages describe a
system that no longer runs; what survives out of them is the libvirt substrate in
`hosts/components/hypervisor`, which the monthly etcd restore drill uses.

A comment that cites a page here cites its path under `docs/archive/`. A `#` line in a template
or a shipped file renders into a manifest or a host package, so editing that citation restarts
the workload or rebuilds the package.

## Plans that left the tree

The target-architecture migration finished on 2026-11-12, and its slice plans are deleted. Every
rule in them that is still in force has a live page. The git tag `archive-2026-12` is the last
commit that holds them all, so a search still works offline:

```bash
git grep '<words>' archive-2026-12 -- docs/archive docs/target-architecture
git show archive-2026-12:docs/archive/render/r1-shadow-render.md
```

A clone without the tag gets it with `git fetch origin tag archive-2026-12`.

| Set | Where its rules live |
|---|---|
| `render/` (4 plans) | [The homelab-render renderer](../deploy/homelab-render.md), [ADR-0028](../adr/0028-the-renderer-supports-a-closed-jinja-subset.md) |
| `docs/target-architecture/docs-guard/` (11 plans) | [ADR-0023](../adr/0023-fact-support-is-a-diff-notice.md), [ADR-0031](../adr/0031-each-kind-of-fact-has-one-stateless-detector.md), `.claude/rules/facts.md` |
| `monitoring/` (7 plans) | [Alert plane rule catalogue](../monitoring/alerting/alert-plane-rules.md), whose *The producer metric contract* is the format every host check writes; [ADR-0026](../adr/0026-one-alert-plane-on-prometheus-and-alertmanager.md); [Healthchecks.io deadman](../monitoring/alerting/healthchecks-io-deadman.md); the `karma` and `loki-homelab` roles' `CLAUDE.md` |
| `deploy/` (7 plans) | [The Flux deploy plane](../deploy/flux-deploy-plane.md), [Landing](../deploy/landing/landing.md), [Secret rotation](../deploy/secret-rotation.md), [Volume snapshot drills](../recovery/drills/volume-snapshot-drills.md), [ADR-0020](../adr/0020-flux-applies-the-cluster-from-a-promoted-artifact.md), [ADR-0022](../adr/0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) |
| `host/` (7 plans) | [Host packages](../deploy/host-packages.md), [The homelab-render renderer](../deploy/homelab-render.md), [The k3s upgrade runbook](../recovery/upgrades/k3s-upgrade.md), the `metallb` role's `CLAUDE.md`, [ADR-0021](../adr/0021-the-host-package-builder-trusts-master-plus-green-ci.md), [ADR-0025](../adr/0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md), [ADR-0029](../adr/0029-each-host-is-configured-by-its-own-package-not-ansible.md) |
