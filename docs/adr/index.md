# Architecture decisions

Records of decisions that shaped this homelab, and why. A decision that is still in force
lives here; the current *state* it produced lives in the reference and runbook pages.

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

An ADR is never deleted or rewritten to match a reversed decision. Write a new one and set
the old one's status to `Superseded by ADR-NNNN`. The record of a decision that turned out
wrong is worth more than the record of one that did not.

## The records

| ADR | Title | Status | Date |
|---|---|---|---|
| [0001](0001-mkdocs-site-with-generated-reference.md) | A MkDocs site whose reference pages are generated from the Ansible tree | Accepted, superseded in part by ADR-0044 | 2026-08-24 |
| [0002](0002-k3s-over-docker-compose-for-the-cluster-nodes.md) | k3s replaces Docker Compose on the two cluster nodes | Accepted | 2026-08-01 |
| [0003](0003-sops-with-age-for-secrets-at-rest.md) | Secrets are encrypted at rest with SOPS and age, in the repo | Accepted | 2026-08-01 |
| [0004](0004-authelia-is-the-single-sign-on-layer.md) | Authelia is the single sign-on layer, enforced at the edge | Superseded by ADR-0045 | 2026-08-01 |
| [0005](0005-traefik-is-the-edge-with-ingressroute-crds.md) | Traefik is the cluster edge, routed by IngressRoute CRDs | Accepted | 2026-08-01 |
| [0006](0006-longhorn-for-cluster-storage.md) | Longhorn provides replicated block storage for the cluster | Accepted | 2026-08-01 |
| [0007](0007-backup-tiering-r2-daily-b2-weekly.md) | Backups are tiered — R2 daily, B2 weekly and sharded across the week | Accepted | 2026-08-16 |
| [0008](0008-16-mib-longhorn-blocks.md) | New Longhorn volumes use 16 MiB blocks | Accepted | 2026-08-16 |
| [0009](0009-networkpolicy-default-deny-ingress.md) | Every pod is fenced by a default-deny ingress NetworkPolicy | Accepted | 2026-08-16 |
| [0010](0010-pull-based-gitops-over-argo-and-flux.md) | The homelab keeps its own pull-based deployer instead of Argo CD or Flux | Superseded by ADR-0020 | 2026-08-21 |
| [0011](0011-one-lock-serialises-every-deploy-path.md) | One lock serialises every path that writes the git tree | Accepted | 2026-08-23 |
| [0012](0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) | A deploy is not finished until the rollout completes and the pod stays up | Accepted | 2026-08-20 |
| [0013](0013-daniel-pi-stays-on-docker.md) | daniel-pi stays on Docker and out of the cluster | Superseded by ADR-0052 | 2026-08-01 |
| [0014](0014-kopia-retired-longhorn-owns-the-b2-credentials.md) | Kopia is retired and Longhorn owns the B2 credentials | Accepted | 2026-08-14 |
| [0015](0015-d2-for-hand-authored-diagrams.md) | A hand-drawn diagram is D2 source in the repo, not Mermaid in the page | Accepted | 2026-08-24 |
| [0016](0016-code-scanning-stays-on-default-setup.md) | Code scanning stays on default setup, and false positives are removed in code | Superseded by ADR-0024 | 2026-09-02 |
| [0017](0017-the-tree-lock-guards-the-tree-not-the-cluster.md) | The tree lock guards the tree, and per-service locks guard the cluster | Superseded by ADR-0029 | 2026-09-11 |
| [0018](0018-the-repository-stays-public-and-ci-stays-hosted.md) | The repository stays public, and CI stays on GitHub-hosted runners | Superseded by ADR-0032 | 2026-09-28 |
| [0019](0019-fact-support-stops-at-the-repo-store.md) | Fact support stops at the repo store, and the lock carries its own retirement test | Accepted | 2026-10-10 |
| [0020](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) | Flux applies the cluster from a promoted artifact | Accepted | 2026-10-12 |
| [0021](0021-the-host-package-builder-trusts-master-plus-green-ci.md) | The host-package builder trusts master plus green CI, and checks no signature | Accepted | 2026-10-14 |
| [0022](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) | The cluster decrypts its own file with its own key, and never secrets.yml | Accepted, superseded in part by ADR-0053 | 2026-10-15 |
| [0023](0023-fact-support-is-a-diff-notice.md) | Fact support is a diff notice, and the lock is retired | Accepted | 2026-10-17 |
| [0024](0024-code-scanning-is-off.md) | Code scanning is off | Accepted | 2026-10-18 |
| [0025](0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md) | SUC upgrades k3s, and `homelab-k3s-restart` restarts it | Accepted | 2026-10-24 |
| [0026](0026-one-alert-plane-on-prometheus-and-alertmanager.md) | One alert plane on Prometheus and Alertmanager; Uptime Kuma retired | Accepted | 2026-10-24 |
| [0027](0027-fanout-batches-stay-on-host-cgroups.md) | Fan-out batches stay on host cgroups, with per-batch limits, not in k8s pods | Accepted | 2026-10-31 |
| [0028](0028-the-renderer-supports-a-closed-jinja-subset.md) | The cluster render supports a closed Jinja subset | Accepted | 2026-11-06 |
| [0029](0029-each-host-is-configured-by-its-own-package-not-ansible.md) | Each host is configured by its own package, and Ansible is gone | Accepted | 2026-11-12 |
| [0030](0030-the-ansible-tree-is-renamed-for-what-it-holds.md) | The ansible/ tree is renamed for what it holds, after its installed readers accept both paths | Accepted | 2026-11-13 |
| [0031](0031-each-kind-of-fact-has-one-stateless-detector.md) | Each kind of documented fact has one home and one stateless detector | Accepted | 2026-11-13 |
| [0032](0032-cis-heavy-jobs-may-run-on-runner-pods.md) | CI's two heavy jobs may run on runner pods, and the repository stays public | Accepted | 2026-11-13 |
| [0033](0033-game-server-replicas-are-runtime-state.md) | A game server's replica count is runtime state, set from deploy.local | Accepted | 2026-11-14 |
| [0034](0034-github-quota-is-budgeted-per-session-in-the-wrappers.md) | GitHub quota is budgeted per session, inside the wrappers that already run gh | Accepted | 2026-11-14 |
| [0035](0035-skeptic-and-implementer-carry-no-maxturns.md) | The skeptic and implementer agents carry no turn cap | Accepted | 2026-11-14 |
| [0036](0036-a-selected-run-proves-its-tree-and-a-nightly-sweep-is-the-net.md) | A selected pull-request run proves its tree, and a nightly sweep is the net for a stale row | Accepted | 2026-11-19 |
| [0037](0037-the-renderer-keeps-jinja-after-ansible.md) | The renderer keeps Jinja after Ansible, and sheds the Ansible model instead | Superseded by ADR-0046 | 2026-11-19 |
| [0038](0038-design-is-checked-where-code-is-written.md) | Design is checked where code is written, and a design finding only takes code out | Accepted, refined in part by ADR-0051 | 2026-11-19 |
| [0039](0039-scripts-is-installed-in-place.md) | scripts/ is installed in place as the one import root, and each tree's own root goes first | Accepted | 2026-11-19 |
| [0040](0040-dead-names-copied-tests-and-unused-parameters-are-gated.md) | Dead names, copied tests and unused parameters are gated, and blind excepts are not | Accepted | 2026-11-19 |
| [0041](0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) | The B2 weekly bucket and the R2 etcd snapshots are locked, and the R2 daily tier is not | Accepted | 2026-11-20 |
| [0042](0042-each-variable-lives-with-what-it-describes.md) | Each variable lives with what it describes, and inventory/ is dissolved | Accepted | 2026-11-25 |
| [0043](0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md) | The vault is exposed to Claude through an OAuth-protected remote MCP server, read-only | Accepted, superseded in part by ADR-0047 | 2026-11-28 |
| [0044](0044-docs-pages-live-in-directories-that-mirror-the-nav.md) | Docs pages live in directories that mirror the site navigation | Accepted | 2026-12-02 |
| [0045](0045-a-routed-service-is-gated-unless-it-records-why-not.md) | A routed service sits behind Authelia unless its entry records why it does not | Accepted | 2026-12-02 |
| [0046](0046-python-builders-render-the-cluster-manifests.md) | Python builders render the cluster manifests, and Jinja keeps the text payloads and host packages | Accepted | 2026-12-03 |
| [0047](0047-the-vault-connector-may-add-notes-but-not-change-them.md) | The vault connector may add notes and append to them, but not change or delete them | Accepted, superseded in part by ADR-0049 | 2026-12-04 |
| [0048](0048-zot-replaces-the-registry-3-mirrors-and-registry-gc.md) | zot replaces the three registry:3 processes and registry-gc, and a tagger holds the keep set | Accepted | 2026-12-04 |
| [0049](0049-the-vault-connector-may-replace-a-section-and-move-a-note.md) | The vault connector may replace a section and move a note, but not delete or overwrite a whole note | Accepted | 2026-12-07 |
| [0050](0050-the-vault-connector-route-admits-only-anthropics-egress.md) | The vault connector's public route admits only Anthropic's egress | Accepted | 2026-12-10 |
| [0051](0051-a-design-finding-is-graded-by-what-leaving-it-costs.md) | A design finding is graded by what leaving the code costs, and keeps the medium floor | Accepted | 2026-12-18 |
| [0052](0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md) | daniel-pi runs its own WireGuard and no Docker, and stays out of the cluster | Accepted | 2026-12-22 |
| [0053](0053-each-secret-has-one-file-encrypted-to-its-readers.md) | Each secret has one file, encrypted to the machines that read it | Accepted | 2026-12-24 |

## The long-form behind a record

Six decisions were worked out at length before they were compressed into a record. Four of
those documents stay live under *Background* in the site navigation, and two sit in the
archive, because the record states the decision and the document holds the evidence for it:

| Document | Record |
|---|---|
| [Longhorn backup tiering](background/longhorn-backup-tiering.md) | [ADR-0007](0007-backup-tiering-r2-daily-b2-weekly.md), [ADR-0008](0008-16-mib-longhorn-blocks.md), [ADR-0041](0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) |
| [NetworkPolicy default-deny](background/networkpolicy-default-deny.md) | [ADR-0009](0009-networkpolicy-default-deny-ingress.md) |
| [Variable layout migration](background/variable-layout-migration.md) | [ADR-0042](0042-each-variable-lives-with-what-it-describes.md) |
| [Renderer options compared](background/renderer-options-comparison.md) | [ADR-0046](0046-python-builders-render-the-cluster-manifests.md) |
| [Argo and Flux evaluation](../archive/gitops-argo-flux-evaluation.md) | [ADR-0010](0010-pull-based-gitops-over-argo-and-flux.md) |
| [Self-hosted runner spike](../archive/self-hosted-runner-spike.md) | [ADR-0018](0018-the-repository-stays-public-and-ci-stays-hosted.md) |

*Background* also lists
[What the target-architecture migration built](background/what-the-migration-built.md), which
describes the result of several records together and links each one.
