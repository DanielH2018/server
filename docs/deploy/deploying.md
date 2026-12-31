# Deploying a Change

A change reaches the homelab in one of two ways. `promote` and Flux apply every k8s change, and
the host packages apply each host's own setup, the Pi's services included. No script deploys a
workload by hand. This page says which path applies a change, how to check it before and after the
merge, and how to retire a service.

!!! warning "A merge is not a deploy"
    `promote` and Flux apply every k8s change after master CI, an image-pin bump and a
    deploy-plane path included, and `land.sh` waits on that promotion. The host packages apply
    the host plane once the builder publishes them. No setup role applies on its own.

## Which path applies a change

- **A k8s role, an inventory value or a shared template:** merge through `land.sh`. `promote`
  publishes the merge commit, Flux applies it, and `land.sh` gates the tags the PR changed. The
  `land-after-merge` skill has the commands, and [Landing](landing/landing.md) has the verdicts. To apply
  a green master commit that no promotion followed, dispatch `promote` with its full 40-hex SHA:
  `gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<sha>`.
- **Anything under `hosts/`:** the builder publishes the package and the
  host's updater installs it ([Host Packages](host-packages.md)). `land.sh` waits for that host.
- **A host's setup or a new host's bring-up:** a host's setup ships in its host package, as the
  bullet above says, and `hosts/bootstrap-host.sh` brings up a new host. [Host Packages](host-packages.md) orders the
  steps for daniel-box and daniel-server, and [Break Glass](../recovery/break-glass.md) for the Pi.

Flux follows the promoted artifact and applies every service's render, so no local command
deploys a workload. [How Flux Deploys](flux-deploy-plane.md) has what it runs and what it
reports.

`homelab-checkout-sync.timer` fast-forwards the primary checkout on daniel-box and on
daniel-server to the newest green master commit. It applies nothing. `hosts/components/checkout-sync/component.yml` holds its
contract.

### A change under `hosts/` is the builder's

The host-package builder on daniel-box applies a change under `hosts/`.
`homelab-builder.timer` builds each changed package from the newest green master commit,
`homelab-repo-sign.service` signs and publishes it, and each host's `homelab-updater.service`
installs it. The host's `homelab-updater-poll.timer` starts that service on a publish, and
`homelab-updater.timer` is the fallback. [Host Packages](host-packages.md) is the runbook.
A key rotation also needs a hand step. The operator generates the replacement key in the signer's GnuPG
home on daniel-box and commits its public half under `hosts/keys/`. The builder's next run then
rewrites the `archive-key.fpr` it checks the keyring against.
[Rotating the archive key](host-packages.md#rotating-the-archive-key-or-recovering-from-a-revoked-one)
has the steps.

### Which image bumps Renovate may automerge

Each k8s role declares its own `k8s_autodeploy` stance
(`k8s/roles/<role>/defaults/main.yml`), which says only whether Renovate may automerge
an image bump. `scripts/lib/k8s_roles.py` collects the roles declaring `false` into the
denylist the Renovate lander reads. `scripts/dev/autodeploy_renovate_paths.py` writes the same
denylist into `renovate.json`'s two no-automerge rules as paths, and the
`autodeploy-renovate-paths` prek hook runs it on each commit that changes a role's flag. A role
on the denylist gets a `manual —` PR.

<!-- Generated from k8s_autodeploy_counts.py, which reads every role's own declaration; edit
     the role's defaults/main.yml, not this table. -->
--8<-- "assets/generated/fragments/autodeploy-coverage.md"

### Who holds the tree lock

This is the one list of the jobs that take `/var/lock/server-git-tree.lock`. Other docs link
here rather than naming the holders themselves. The table is generated from the templates that
take the lock, so a new holder appears in it without an edit. Cadences are in
[Scheduled Jobs](../reference/crons.md).

--8<-- "assets/generated/fragments/tree-lock-holders.md"

No cron takes the lock. docs-refresh commits in its own worktree, which
`hosts/components/docs-refresh/templates/docs-refresh.sh.j2:prepare_tree` prepares, so it never writes the primary
checkout.

## Checking a k8s change before it merges

Each check catches something the others miss, so pick by the question.

| Check | What sees the manifests | Catches |
|---|---|---|
| `prek run --all-files` | nothing (renders locally, then parses and schema-checks) | Jinja indent bugs, invalid YAML, duplicate keys, **undefined fields and wrong types** (`scripts/validate/validate_lib/k8s_schema.py:schema_error`), CRD objects included, except a CRD kind that no vendored upstream manifest defines (`scripts/validate/validate_lib/k8s_schema.py:crd_schema_error`) |
| `uv run python scripts/renderer/homelab_render.py cluster --out <dir> --role <tag>` | nothing — it reads the git tree alone (`scripts/renderer/homelab_render.py:cluster`) | what Flux would receive for the tag, the secret rules and what the renderer refuses; read the files under `<dir>/cluster/<tag>/` |
| `uv run python scripts/validate/render_diff_gates.py --base origin/master`, which CI's `pr_gates` job runs, and CI's flux round trip job, `flux_roundtrip` (both in `.github/workflows/ci.yml`) | nothing — the gates compare commits, so **commit first**: an uncommitted edit is invisible to them (`scripts/validate/render_diff_gates.py:render_side`) | a removed object with no `Removes-Object:` line (`scripts/validate/render_diff_gates.py:removal_problems`), and a render `flux build` cannot build |
| CI's `flux_roundtrip` job, steps `Render the cluster bundle as promote does`, `Check the cluster bundle` and `Scan the cluster bundle for secrets` (the `ci-bundle-scan-matches-promote` row of `tests/repo/census_rows/test_census_rows_workflows.py` holds them to promote's render job) | nothing — it renders the bundle the way promote's render job does | a file the bundle lacks, holds twice or should not hold (`scripts/deploy_tools/bundle_census.py:census`), and a secret gitleaks finds in the rendered bundle, which promote's `Scan the bundle for secrets` step would refuse after the merge. A template's `# gitleaks:allow` does not exempt a line, because the renderer drops YAML comments |
| CI's `flux_roundtrip` job, last step, `scripts/deploy_tools/ci_images.py:build` over that bundle, on a pull request only | nothing — it builds, without pushing, each image context whose content tag the base commit (`HEAD^1` of the merge ref) does not also render | a context that cannot build, such as a broken Dockerfile or a base digest that cannot be pulled, which promote's `images` job would fail on after the merge, stopping every promotion |

No check here covers admission refusals, immutable fields, scheduling, PVC binding, probe or
rollout behaviour. Those show only after Flux applies the tag.

## Verify twice

A landed change has two questions and one command only answers the first.

```bash
uv run python scripts/diagnostics/probe.py health <service>
```

That gates the rollout and a 180-second restart window — see
[A Deploy Waits for Healthy Pods](../adr/0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md). It exits 0 only
when the workload is fully rolled out and nothing has restarted recently, and it fails closed
on an unreadable restart time. On a k8s tag it then reads the tag's firing alerts and
ingress probes (`docs/claude/claude-tooling.md` has the selector).

**It cannot see whether your change took effect.** Two standing examples:

- An Authelia 302 fires in the middleware before the backend is reached, so a redirect proves
  the edge is up and nothing about the workload.
- Grafana panels can render nothing behind a 1/1 pod, with clean migrations and no errors.

So exercise the thing you actually changed as well.

When the health gate fails, read the failing workload before you report:

```bash
kubectl -n <namespace> rollout status deployment/<service> --timeout=120s
kubectl -n <namespace> get pods -l app=<service>
kubectl -n <namespace> describe pod <pod>
kubectl -n <namespace> logs <pod> --tail=50
```

- **A pod that stays `Running` but never becomes ready has a failing probe**, not a failed
  deploy. `describe` shows it under Events.
- **A ConfigMap or Secret change that seems to have no effect:** the renderer stamps
  `checksum/restart` on the pod template of each workload that reads one
  (`scripts/renderer/renderer_lib/restart.py`), so check that the annotation moved. For a stale
  Secret key, see `.claude/rules/k8s-templates.md`, *Removing a key from a Secret*.

## Undo a change or lift a deploy hold

[How Flux Deploys](flux-deploy-plane.md#a-held-or-failed-deploy) has the steps for a held or failed
deploy. To back out a change that passed, follow
[Undo a change](flux-deploy-plane.md#undo-a-change).

## Working alongside other sessions

- Scope a landing to your own PR. A shared SHA range covers other sessions' work too, and
  landing another session's half-finished work is not yours to do.

## Retiring a k8s service

To retire a k8s service, follow
[*Retiring a flux-owned service*](flux-deploy-plane.md#retiring-a-flux-owned-service).

Retiring a service does not delete the volume's existing Longhorn backups. Once the volume is gone,
no RecurringJob selects it, so no `retain` ever prunes them. To finish the retirement, read
which target holds them from the BackupVolume's `spec.backupTargetName`:

```bash
kubectl -n longhorn-system get backupvolumes.longhorn.io | grep <pvc-name>
```

1. Run `scripts/backup/longhorn_reap.py backups` as a dry run; its `--help` has both command
   lines. It lists them under `orphaned (volume deleted)`, whichever target holds them. **Read the
   whole list.** The next command deletes the backups of every volume on it, so go on only when it
   names the retired service alone. Never run it while a restore is open: a volume that is not
   restored yet looks deleted too.
1. On `default` (B2), check the day's Class C use on the Backblaze console's *Caps & Alerts*
   page. The delete costs about 12 to 220 Class C calls a backup, against 2,500 a day.
1. Run it again with `--apply-deleted-volumes`, which deletes them through Longhorn, at most
   `--max-deletions` a run.
1. Delete the BackupVolume by hand, once it holds no backup. It outlives its backups. **Deleting a
   BackupVolume deletes every backup it still holds.**

## The deploy queue page

`deploy.<domain>` or `deploy.local.<domain>` (Authelia two-factor) shows landings in flight,
recently finished landings and open changes. It starts no landing: run `land.sh` from a terminal
or a session. Its cancel button asks first, then stops a listed landing.
[The Deploy Page](landing/deploy-page.md#needs-attention) says what each row under *Needs
attention* wants and which rows clear by themselves.
