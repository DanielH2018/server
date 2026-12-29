# All Decisions

Each page in this section records one decision that shaped the homelab: what was chosen, why, and
what it costs. The first table lists every decision in force, newest first. A page elsewhere on
the site says how the thing works today, and links here for the reason.

## In force

| Decision | What it says | Date |
|---|---|---|
| [Zensical Builds the Docs Site](0055-zensical-builds-the-docs-site.md) | Zensical builds this site in place of MkDocs, and the site keeps its look | 2026-12-29 |
| [Each Secret Has Its Own File](0053-each-secret-has-one-file-encrypted-to-its-readers.md) | Each secret has one file, encrypted to the machines that read it | 2026-12-24 |
| [daniel-pi0 Runs WireGuard Without Docker](0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md) | daniel-pi0 runs its own WireGuard and no Docker, and stays out of the cluster | 2026-12-22 |
| [How Design Findings Are Graded](0051-a-design-finding-is-graded-by-what-leaving-it-costs.md) | A design finding is graded by what it costs to leave the code as it is | 2026-12-18 |
| [Only Anthropic Reaches the Vault Connector](0050-the-vault-connector-route-admits-only-anthropics-egress.md) | The vault connector's public route admits only Anthropic's egress | 2026-12-10 |
| [Claude May Edit and Move Vault Notes](0049-the-vault-connector-may-replace-a-section-and-move-a-note.md) | The vault connector may replace a section and move a note, but not delete or overwrite a whole note | 2026-12-07 |
| [Claude May Add Vault Notes](0047-the-vault-connector-may-add-notes-but-not-change-them.md) | The vault connector may add notes and append to them, but not change or delete them. [Claude May Edit and Move Vault Notes](0049-the-vault-connector-may-replace-a-section-and-move-a-note.md) changes part of it | 2026-12-04 |
| [zot Serves Container Images](0048-zot-replaces-the-registry-3-mirrors-and-registry-gc.md) | One zot registry holds the lab's container images, and a tagger marks which ones to keep | 2026-12-04 |
| [Python Builds the Cluster Manifests](0046-python-builders-render-the-cluster-manifests.md) | Python builders render the cluster manifests, and Jinja keeps the text payloads and host packages | 2026-12-03 |
| [Docs Folders Match the Sidebar](0044-docs-pages-live-in-directories-that-mirror-the-nav.md) | Docs pages live in directories that mirror the site navigation | 2026-12-02 |
| [Services Need a Login by Default](0045-a-routed-service-is-gated-unless-it-records-why-not.md) | A routed service sits behind Authelia unless its entry records why it does not | 2026-12-02 |
| [Claude Can Read the Obsidian Vault](0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md) | The vault is exposed to Claude through an OAuth-protected remote MCP server, read-only. [Claude May Add Vault Notes](0047-the-vault-connector-may-add-notes-but-not-change-them.md) changes part of it | 2026-11-28 |
| [Variables Live with What They Describe](0042-each-variable-lives-with-what-it-describes.md) | Each variable lives with what it describes, and inventory/ is dissolved | 2026-11-25 |
| [No Self-Hosted CI Runner](0054-ci-gets-no-self-hosted-runner.md) | Every CI job runs on GitHub's runners, and the homelab pays for no GitHub plan | 2026-11-20 |
| [Locked Backup Buckets](0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) | The B2 weekly bucket and the R2 etcd snapshots are locked, and the R2 daily tier is not | 2026-11-20 |
| [Pull Requests Run Only Affected Tests](0036-a-selected-run-proves-its-tree-and-a-nightly-sweep-is-the-net.md) | A pull request runs the tests its changes can affect, and a nightly run covers all of them | 2026-11-19 |
| [Design Checks While Writing Code](0038-design-is-checked-where-code-is-written.md) | Design is checked where code is written, and a design finding only takes code out. [How Design Findings Are Graded](0051-a-design-finding-is-graded-by-what-leaving-it-costs.md) changes part of it | 2026-11-19 |
| [How Scripts Import Each Other](0039-scripts-is-installed-in-place.md) | Every script imports from `scripts/`, which is installed in place | 2026-11-19 |
| [Checks for Dead and Copied Code](0040-dead-names-copied-tests-and-unused-parameters-are-gated.md) | A check refuses unused names, copied tests and unused parameters | 2026-11-19 |
| [Game Servers Are Started from the Deploy Page](0033-game-server-replicas-are-runtime-state.md) | The deploy page starts and stops a game server, and git does not record which are running | 2026-11-14 |
| [A GitHub API Budget per Session](0034-github-quota-is-budgeted-per-session-in-the-wrappers.md) | Each Claude session gets a share of the GitHub API quota | 2026-11-14 |
| [No Turn Limit for Two Claude Agents](0035-skeptic-and-implementer-carry-no-maxturns.md) | The skeptic and implementer agents carry no turn cap | 2026-11-14 |
| [The Ansible Folder Is Renamed](0030-the-ansible-tree-is-renamed-for-what-it-holds.md) | The `ansible/` folder is renamed for what it holds: `k8s/`, `hosts/` and `estate/` | 2026-11-13 |
| [One Check per Kind of Fact](0031-each-kind-of-fact-has-one-stateless-detector.md) | Each kind of documented fact has one home and one stateless detector | 2026-11-13 |
| [Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md) | Each host is configured by its own package, and Ansible is gone | 2026-11-12 |
| [A Limited Jinja for Templates](0028-the-renderer-supports-a-closed-jinja-subset.md) | The renderer accepts a fixed list of Jinja features and refuses the rest | 2026-11-06 |
| [Claude Batches Run on the Hosts](0027-fanout-batches-stay-on-host-cgroups.md) | Fan-out batches stay on host cgroups, with per-batch limits, not in k8s pods | 2026-10-31 |
| [How k3s Is Upgraded and Restarted](0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md) | The System Upgrade Controller upgrades k3s, and `homelab-k3s-restart` restarts it | 2026-10-24 |
| [One Alert System](0026-one-alert-plane-on-prometheus-and-alertmanager.md) | Prometheus and Alertmanager carry every alert, in place of Uptime Kuma | 2026-10-24 |
| [Code Scanning Is Off](0024-code-scanning-is-off.md) | Code scanning is off | 2026-10-18 |
| [Fact Checks Are a Notice on Each Change](0023-fact-support-is-a-diff-notice.md) | A change that touches what an instruction file cites prints a notice, and blocks nothing | 2026-10-17 |
| [The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) | The cluster holds a key of its own and decrypts only the secrets meant for it. [Each Secret Has Its Own File](0053-each-secret-has-one-file-encrypted-to-its-readers.md) changes part of it | 2026-10-15 |
| [What the Host Package Builder Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md) | The host-package builder trusts master plus green CI, and checks no signature | 2026-10-14 |
| [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) | Flux applies the cluster from a promoted artifact | 2026-10-12 |
| [Fact Checks Cover Only the Repo](0019-fact-support-stops-at-the-repo-store.md) | The fact checks read the repository's instruction files and not Claude's memory files | 2026-10-10 |
| [This Docs Site](0001-mkdocs-site-with-generated-reference.md) | This site is static pages behind a login, and its reference tables are generated from the repository. [Docs Folders Match the Sidebar](0044-docs-pages-live-in-directories-that-mirror-the-nav.md) and [Zensical Builds the Docs Site](0055-zensical-builds-the-docs-site.md) change parts of it | 2026-08-24 |
| [Diagrams Drawn in D2](0015-d2-for-hand-authored-diagrams.md) | A hand-drawn diagram is D2 source in the repo, not Mermaid in the page | 2026-08-24 |
| [One Lock for Every Git Tree Write](0011-one-lock-serialises-every-deploy-path.md) | One lock serialises every path that writes the git tree | 2026-08-23 |
| [A Deploy Waits for Healthy Pods](0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) | A deploy is not finished until the rollout completes and the pod stays up | 2026-08-20 |
| [Daily Backups to R2, Weekly to B2](0007-backup-tiering-r2-daily-b2-weekly.md) | Backups are tiered — R2 daily, B2 weekly and sharded across the week | 2026-08-16 |
| [16 MiB Longhorn Blocks](0008-16-mib-longhorn-blocks.md) | New Longhorn volumes use 16 MiB blocks | 2026-08-16 |
| [Pods Refuse Traffic by Default](0009-networkpolicy-default-deny-ingress.md) | Every pod is fenced by a default-deny ingress NetworkPolicy | 2026-08-16 |
| [Longhorn Replaces Kopia for Backups](0014-kopia-retired-longhorn-owns-the-b2-credentials.md) | Kopia is retired and Longhorn owns the B2 credentials | 2026-08-14 |
| [k3s Runs the Cluster](0002-k3s-over-docker-compose-for-the-cluster-nodes.md) | k3s replaces Docker Compose on the two cluster nodes | 2026-08-01 |
| [Secrets Encrypted in Git](0003-sops-with-age-for-secrets-at-rest.md) | Secrets are encrypted at rest with SOPS and age, in the repo | 2026-08-01 |
| [Traefik as the Web Entry Point](0005-traefik-is-the-edge-with-ingressroute-crds.md) | Traefik is the cluster edge, routed by IngressRoute CRDs | 2026-08-01 |
| [Longhorn for Cluster Storage](0006-longhorn-for-cluster-storage.md) | Longhorn provides replicated block storage for the cluster | 2026-08-01 |

## Replaced

A decision that was reversed keeps its page, because the reason it turned out wrong is worth
keeping. The page that replaced it says what happens now.

| Decision | What it said | Replaced by | Date |
|---|---|---|---|
| [The Renderer Keeps Jinja](0037-the-renderer-keeps-jinja-after-ansible.md) | The renderer keeps Jinja after Ansible, and sheds the Ansible model instead | [Python Builds the Cluster Manifests](0046-python-builders-render-the-cluster-manifests.md) | 2026-11-19 |
| [Heavy CI Jobs May Run in the Cluster](0032-cis-heavy-jobs-may-run-on-runner-pods.md) | CI's two heavy jobs may run on runner pods, and the repository stays public | [No Self-Hosted CI Runner](0054-ci-gets-no-self-hosted-runner.md) | 2026-11-13 |
| [CI Only on GitHub's Runners](0018-the-repository-stays-public-and-ci-stays-hosted.md) | The repository stays public, and CI stays on GitHub-hosted runners | [Heavy CI Jobs May Run in the Cluster](0032-cis-heavy-jobs-may-run-on-runner-pods.md) | 2026-09-28 |
| [Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md) | The tree lock guards the tree, and per-service locks guard the cluster | [Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md) | 2026-09-11 |
| [Code Scanning on Default Setup](0016-code-scanning-stays-on-default-setup.md) | Code scanning stays on default setup, and false positives are removed in code | [Code Scanning Is Off](0024-code-scanning-is-off.md) | 2026-09-02 |
| [A Homemade Deployer over Argo CD and Flux](0010-pull-based-gitops-over-argo-and-flux.md) | The homelab keeps its own pull-based deployer instead of Argo CD or Flux | [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) | 2026-08-21 |
| [Authelia for Every Login](0004-authelia-is-the-single-sign-on-layer.md) | Authelia is the single sign-on layer, enforced at the edge | [Services Need a Login by Default](0045-a-routed-service-is-gated-unless-it-records-why-not.md) | 2026-08-01 |
| [daniel-pi0 on Docker](0013-daniel-pi-stays-on-docker.md) | daniel-pi0 stays on Docker and out of the cluster | [daniel-pi0 Runs WireGuard Without Docker](0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md) | 2026-08-01 |

## Background pages

Some decisions were worked out at length first. These documents hold that evidence:

| Document | Decision |
|---|---|
| [Longhorn Backup Tiers](background/longhorn-backup-tiering.md) | [Daily Backups to R2, Weekly to B2](0007-backup-tiering-r2-daily-b2-weekly.md), [16 MiB Longhorn Blocks](0008-16-mib-longhorn-blocks.md), [Locked Backup Buckets](0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) |
| [NetworkPolicy default-deny](background/networkpolicy-default-deny.md) | [Pods Refuse Traffic by Default](0009-networkpolicy-default-deny-ingress.md) |
| [Where Variables Live](background/variable-layout-migration.md) | [Variables Live with What They Describe](0042-each-variable-lives-with-what-it-describes.md) |
| `docs/internal/renderer-options-comparison.md` | [Python Builds the Cluster Manifests](0046-python-builders-render-the-cluster-manifests.md) |
| [Argo and Flux evaluation](../archive/gitops-argo-flux-evaluation.md) | [A Homemade Deployer over Argo CD and Flux](0010-pull-based-gitops-over-argo-and-flux.md) |
| [Self-hosted runner spike](../archive/self-hosted-runner-spike.md) | [CI Only on GitHub's Runners](0018-the-repository-stays-public-and-ci-stays-hosted.md) |

[How the Lab Fits Together](../how-the-lab-fits-together.md) describes the result of
several decisions together and links each one.

## How to name one

A record's number lives in its file name, its `id:` and the `# DECIDED:` markers in code. No text
a reader sees carries it. The heading, the `title:` and the sidebar entry are the same short
title-case sentence, and another page links the record by that title.
`scripts/tests/test_mkdocs_config.py` holds the headings to the sidebar.

## When to write one

Write an ADR when the reasoning behind a decision outgrows one commit message. The choice and
one reason stay at the code line they govern, as a `# DECIDED:` comment — that is what a
reviewer trips over before they spend an hour re-deriving it.

An ADR is the long-form why; the marker is the pointer. Where both exist they reference each
other, and `tests/repo/docs/test_adr_links.py` fails if either direction breaks.

The marker keeps `# DECIDED:` literal and carries the reference after it —
`# DECIDED: … (ADR-0011)`, never `# DECIDED (ADR-0011):`. The reviewer brief greps the
literal form, so moving the colon hides the marker from the one reader who needs it.

## Writing and citing a marker

Write the marker, the choice and one reason, in at most three lines. Anything else that a
marker could carry goes stale without failing, so it has another home:

- **A guard** ("do not remove this, or X breaks") is a test whose failure message gives the
  reason.
- **Evidence**, such as a measurement, an incident or a rejected option, goes in the commit
  message, or in an ADR when it is long. Both carry a date, so a reader knows how old they are.
- **How another file works** goes in that file's docstring.

A longer marker fails `tests/repo/ratchets/test_allowlist_ratchets.py`, in every tracked file but
Markdown. `tests/repo/long_rulings_allowlist.txt` lists the files that still hold longer ones.

To read the evidence behind a line, run `why.py`. It searches history for the marker's opening
words, so it finds the first commit after a file moved, where `git blame` stops at the move:

```bash
uv run python scripts/dev/why.py k8s/roles/netpol-baseline/builder.py:300
```

To shorten a marker, cut its end and keep its opening words, or that search loses it.

Cite a marker by its text, not its line. This command finds the live example wherever it lands:

```bash
git grep -n 'DECIDED:' -- hosts scripts
```

The marker it finds reads `the lock order is server-deploy-all.lock first … then each service's
own lock in sorted order.`

A marker is a prior, not a verdict. Contradict one with new evidence at a cited `file:line`, and
name the marker you are contradicting. The marker is what carries the decision to the agent that
would otherwise re-open it.

## Superseding

Never delete an ADR, and never rewrite its decision or its reasons to match a reversed one.
Write a new ADR and set the old one's status to `Superseded by ADR-NNNN`. The record of a
decision that turned out wrong is worth more than the record of one that did not.

Keep the rest of a record true. Its opening says what holds today. When the system moves on
without reversing the decision, correct the opening and add a line under *What changed since*.
