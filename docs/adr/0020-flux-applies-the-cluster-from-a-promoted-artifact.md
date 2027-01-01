---
id: "0020"
title: Flux Deploys the Cluster
status: Accepted
date: 2026-10-12
governs: []
---

# Flux Deploys the Cluster

CI renders the cluster's manifests, a `promote` workflow releases them, and Flux applies them. The
decision holds.

## Status

Accepted on 2026-11-06. It supersedes
[A Homemade Deployer over Argo CD and Flux](0010-pull-based-gitops-over-argo-and-flux.md).

## Context

[That record](0010-pull-based-gitops-over-argo-and-flux.md) deferred Flux on three grounds: a
controller had no equivalent for the deployer's decision logic, Ansible had to stay the renderer and
secret plane, and `daniel-box` had little spare memory.

[The target design](../archive/design.md) measured all three again. The deployer's logic had grown
from 1,928 to 9,499 lines. Flux decrypts age natively. `daniel-box` read 44% to 54% memory, against
65% before. On 2026-10-12 the operator ruled that the target design is the source of truth.

## Decision

CI renders every k8s manifest and publishes the result as an OCI artifact. A `promote` workflow
moves the tag that Flux follows, and Flux applies the artifact server-side with prune and wait.
Nothing else applies a k8s workload. [The contracts](../archive/contracts.md) define the artifact,
its promotion and the Flux objects.

Every service in `k8s/services.yml` is Flux's. A service stays Flux-owned or retires: the operator
ruled on 2026-11-06 that none moves back to Ansible. A bad change reverts through `promote`, or is
held by the `DEPLOY_HOLD` repository variable.

Host changes ship separately
([Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md)).

## Consequences

**Publishing refuses to drop core services.** It fails when the list loses `coredns`, `longhorn`,
`metallb` or `traefik` (`scripts/deploy_tools/bundle_census.py:PUBLISH_FLOOR`).

**Removing a service from the bundle deletes its objects**, and a revert does not bring them back.

- Each service's own Kustomization, its `-snapshot`, `-prepull`, `-precheck` and `-verify` take
  Flux's default deletion policy, so they delete what they own when `prune` is true. A role with
  `flux_prune: false` keeps the objects of its own Kustomization.
- `flux`, the `-deferred` kind and the shared kinds keep `deletionPolicy: Orphan`.
- PersistentVolumeClaims and Namespaces are exempt from pruning
  (`scripts/renderer/renderer_lib/prune_label.py:EXEMPT_KINDS`), so a retired service leaves its data
  in place. A PersistentVolume has no exemption, so `scripts/deploy_tools/tag_rule.py` refuses to
  drop a service whose render holds one.
- The required `flux-deletion-drill` check proves the policy in a throwaway cluster.

**`promote` and `DEPLOY_HOLD` provide the rollback and the hold.**

- A promotion that fails verification makes the `settle` job write `DEPLOY_HOLD`, and `land.sh` ends
  `deploy-failed` with cause `promote-held`. A session that holds the tested fix clears a `failed=`
  hold through `land.sh --clear-deploy-hold`, which refuses unless the cluster is back on
  `last-good` (operator, 2027-01-01). Every other hold is the
  operator's to clear ([Clearing a hold](../deploy/flux-deploy-plane.md#clearing-a-hold)).
- `promote.py` refuses a bundle that loses an object no `Removes-Object` trailer declares
  (`scripts/deploy_tools/object_loss.py`).
- `promote` defers a promotion that the weekly reboot would cut short
  (`scripts/deploy_tools/promote_lib/reboot_window.py`).

**The soak Job marks each judged promotion in Grafana.** It prints an `event=deploy` line, which the
"Deploys" annotation reads from Loki, with `result=ok` or `result=fail`. A pass that judged no
service prints none.

**`land.sh` waits on the cluster, never on one `promote` run**, because GitHub can evict a queued
run and a later run can promote a newer commit. `promote_lib/wait.py:land_wait` ends one of three ways:

- `settled`: every Kustomization that the commit changed, and `homelab`, is Ready at that commit or a
  descendant, and `flux/soak` reads `success`.
- `deploy-failed` with cause `promote-held`: `DEPLOY_HOLD` reads anything but `none`.
- `gave-up` with cause `promote-timeout`: twice the promote timeout passes.

**A later promotion can supersede one still being verified.** `decide` promotes T over an in-flight P
only when `DEPLOY_HOLD` reads `none`, P has no failure, their changes do not overlap, neither
touches `longhorn`, `flux` or `cluster-vars`, and no verification has been superseded already.
`scripts/deploy_tools/promote_lib/supersede.py` states every condition. One verification then covers
both commits, and P's run prints `superseded` and writes nothing.

**Deploys depend on GitHub and GHCR.** [Break-glass](../recovery/break-glass.md) covers an outage of
either, with a key pair the operator holds.

**Flux is something to upgrade.** Renovate opens a manual pull request for each Flux release
([upgrading Flux](../deploy/flux-deploy-plane.md#upgrading-flux)). On 2026-10-12 the operator
accepted a Flux release that listed Kubernetes up to 1.36 while the cluster ran 1.37.

## Governs

No `# DECIDED:` marker names this record, so `governs:` is empty. The tests named under
*Consequences* enforce the decision: the publish floor, the entry-point census, the `ChangeSet` test
and the deletion drill.
