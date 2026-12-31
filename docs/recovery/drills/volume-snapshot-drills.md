# Rolling a Volume Back

A flux-owned snapshot role takes a Longhorn snapshot in its `<tag>-snapshot` Job before a change
applies. When `promote` holds a failed revision of such a role without resetting `prod`, the
operator follows *The revert runbook* below. When the revert tool stops halfway, follow
[If the revert stops partway](#if-the-revert-stops-partway). `k8s/roles/volume-snapshot/CLAUDE.md` holds the rules for editing the role.

Text rules read the runbook: the `RunbookRule` rows of
`tests/repo/census_rows/test_runbook_rules.py`.
`scripts/renderer/job_files/flux_snapshot.py` is the authority on what the Job does; where a
paragraph here disagrees with it, the script is right.

## The revert runbook

Every step that writes to the cluster or to `DEPLOY_HOLD` is **operator-only**. The agent's
permissions deny `sudo` and every `kubectl` write, and plain `kubectl` is read-only. The
design of the hold is in `docs/deploy/flux-deploy-plane.md`, *Snapshot roles hold without a reset*.

The runbook starts from a stateful hold. When a failed revision R gave a snapshot role a new
version, `promote` writes `DEPLOY_HOLD` as `<R> stateful=<names>`, does **not** reset `prod`, and
posts to the `discord_alert_webhook` channel. The post lists every changed tag and every
Kustomization that failed or timed out, each marked as a snapshot role or not. For each role
with a new version it prints that role's `digest8`, the snapshot prefix of each claim,
and a command block in Branch 1's order: the classify command, two suspends, one revert run,
and two resumes. Beside the classify command it prints the string a role that attempted R
reads there, `prod@sha256:<digest>`.

### Choosing the branch

Two reads come first, both with the read-only `kubectl`, and both before any reset. A reset
prunes R's soak Job together with its pod, and the first read needs that pod.

- **Which services the soak named**, when `soak` failed. The soak Job writes them to its
  termination message. The post names the Job and prints the read:
  `kubectl -n flux-system get pods -l job-name=<soak Job> -o jsonpath='{.items[*].status.containerStatuses[0].state.terminated.message}'`.
- **Which roles with a block in the post attempted R.** For each one, run the post's classify
  command, `kubectl -n flux-system get kustomization <s> -o jsonpath='{.status.lastAttemptedRevision}'`,
  and compare what it prints with the value the post prints beside it,
  `prod@sha256:<digest of sha-<R>>`. Equal means the role attempted R. Any other value means
  it did not. The field holds a tag and a digest, never a commit, so a comparison with R's
  SHA never matches. That mistake reads every role as blocked and sends a failed snapshot
  role to Branch 2.
    - Cross-check the comparison value. While the hold keeps `prod` at R,
      `kubectl -n flux-system get ocirepository homelab -o jsonpath='{.status.artifact.revision}'`
      prints the same `prod@sha256:` value. This read is valid only before any reset.
    - A role that an upstream failure blocked never reads R's value there, so its data is
      unchanged. It took no snapshot for R, so `scripts/backup/volume_revert.py` would refuse it with
      `no snapshot named '<prefix>*' exists for Longhorn volume <volume>`. Leave it out of Branch 1.

Then pick the branch:

- **Branch 1** when a role with a block attempted R and failed: its `<s>` or
  `<s>-verify` failed or timed out, or the soak named its service.
- **Branch 3** when a `<s>-snapshot` Job failed on a full cap.
- ***A verify Job that failed for an environmental reason*** below, when the only failure
  is a `<tag>-verify` Job whose log names an environmental cause, such as
  `crowdsec-verify` naming the evidence channel. Check this before Branch 2, whose forward
  revert would revert a sound commit.
- **Branch 2** otherwise.

### Branch 1: a snapshot role failed

A reset moves `prod` for the whole bundle, so it rolls back every changed role, not only the
failed one. So revert every role with a block in the post that attempted R, each from its own
block. A role that did not attempt R needs no step, because the reset leaves it on the spec it
already runs. A changed snapshot role without a block needs none either: only its settings
changed, so its data suits both revisions. Run the steps in this order. Resuming comes last, because a
resumed `<s>` re-applies whatever `prod` names.

1. **Suspend every role you revert, before any revert.** For each role, suspend
   `<s>-snapshot`, then `<s>`:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization <name> --type merge \
      --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
    ```

   The field manager keeps each suspend in place through every reconcile of the
   Kustomization that applies the suspended object: the root, and `flux-deferred`. The root therefore needs no suspend of its own.

2. **Revert the volumes, one run per role.** Run the revert line of each role's block in the
   post, exactly as printed. Each line carries that role's own `digest8` and claims, and the
   script takes one service per run. Do not assemble the line by hand from another role's
   block. *The entry point* below describes the script. It leaves each Deployment at zero
   replicas.
3. **Reset `prod`.** Dispatch the reset input:
   `gh workflow run promote.yml -R DanielH2018/server --ref master -f reset_to_last_good=true`.
   The stateful hold names `prod`'s commit, so the reset's in-flight check passes. Then wait
   until the `OCIRepository` `homelab` reports `last-good`'s commit. This read must print
   `master@sha1:<last-good SHA>`:
   `kubectl -n flux-system get ocirepository homelab -o jsonpath='{.status.artifact.metadata.org\.opencontainers\.image\.revision}'`.
   The `revision` field of the artifact holds a digest, not a commit, so it cannot answer
   this wait. The held revision's soak Job then fails by itself within one poll (15s),
   because `homelab` no longer holds its commit.
4. **Resume each reverted role, in the post's order.** Resume `<s>-snapshot`, then `<s>`:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization <name> --type merge \
      --field-manager=homelab-operator -p '{"spec":{"suspend":false}}'
    ```

   The snapshot Job for `last-good`'s digest runs again with a fresh token. Then `<s>`
   applies `last-good`'s spec, which restores the replica count.

5. **Clear the hold.** `land.sh` refuses the revert of the failed commit while the hold stands. So
   merge the revert by hand, then clear the hold and dispatch `promote`, in the order that
   [Undo a change](../../deploy/flux-deploy-plane.md#undo-a-change) gives under *While a hold stands*.

A co-changed role that attempted R and applied it successfully may skip steps 1, 2 and 4
only when the operator records in the hold's thread that its R-written data suits
`last-good`'s image. The reset then rolls it back without a revert. Without that record,
revert it.

### Branch 2: no role with a new version failed

The failures are in roles without a block in the post, or in a `<s>-snapshot` Job that
failed for a reason other than a full cap before `<s>` attempted R. No volume needs a
revert, so skip Branch 1's steps 1 to 4. The default is a forward revert: merge the revert of
the commit that broke the failing tag by hand, then clear the hold and dispatch `promote`, in the
order that [Undo a change](../../deploy/flux-deploy-plane.md#undo-a-change) gives under *While a hold
stands*. The roles with a block stay at R, which they applied successfully. Reset `prod` instead only
after confirming that the data of each still suits `last-good`'s image.

### Branch 3: a snapshot Job failed on a full cap

The role never applied R, so its data is unchanged. The Job's failure names the cap, the
space in use and the headroom. `scripts/renderer/job_files/flux_snapshot.py:check_cap` holds
the check. Delete that volume's older snapshots by hand. Then delete
the failed Job so that Flux creates it again. Both are `kubectl` writes. Then clear the hold
with `gh variable set DEPLOY_HOLD --body none -R DanielH2018/server` and dispatch `promote`
for R.

To list the snapshots and see which are ready:

```bash
kubectl -n longhorn-system get snapshots.longhorn.io \
  -o custom-columns=NAME:.metadata.name,READY:.status.readyToUse --no-headers | grep '^autodeploy-'
```

### A verify Job that failed for an environmental reason

A `<tag>-verify` Job can fail while R itself is sound. On 2026-11-12, `crowdsec-verify`
failed because Prometheus could not scrape daniel-pi0, which was out of memory and rebooting. Its log line names the cause: `crowdsec_verify.py` names the evidence channel and
this section. Nothing applied R wrongly, so no volume needs a revert and no commit needs a
forward revert.

**Clearing the hold alone re-holds.** The Job's name derives from its inputs, so the next
promotion applies the same name. Flux never re-runs a Job that already failed under that
name, so the verify fails again with no new run. Delete the Job first. Every step that
writes is **operator-only**.

1. **Read the failed Job's log** to confirm the cause was environmental:
   `kubectl -n homelab logs job/<the failed Job>`.
2. **Wait until the cause has settled.** For `crowdsec-verify`, the series
   `CHANNEL_UP` in `k8s/roles/crowdsec/files/crowdsec_verify.py` names reads 1 again in
   Prometheus.
3. **Delete the failed Job**, so that Flux creates it again:

    ```bash
    sudo k3s kubectl -n homelab delete job <the failed Job>
    ```

4. **Clear the hold** with `gh variable set DEPLOY_HOLD --body none -R DanielH2018/server`,
   and dispatch `promote` for R.

### The entry point

`scripts/backup/volume_revert.py` runs on daniel-box. It takes
`--service`, one `--claim` per PVC, `--sha` (the role's `digest8`) and `--namespace`. The hold
post prints one line per role and namespace in this shape:

```bash
sudo .venv/bin/python -B scripts/backup/volume_revert.py --service <s> --namespace <ns> \
  --sha <digest8> --claim <claim> --apply
```

- **It reads the `<tag>-snapshot` Job's snapshots unchanged.** The Job names each one
  `autodeploy-<tag>-<digest8>-<claim>-<token>`, the shape `volume-snapshot` uses. The script
  builds its prefix with `scripts/renderer/renderer_lib/snapshot.py:snapshot_name`, and
  `--sha` takes eight or more lowercase hex digits verbatim. Read `digest8` from the snapshot's
  name. The hash that ends the Job's name, `snapshot-<tag>-<spec digest8>`, is a different digest.
- **Its dry run answers whether a snapshot exists.** Drop `--apply` and run it as yourself with
  `uv run python`. It resolves each claim and prints the snapshot a real run would revert to.
- **It finds every claim's snapshot before it scales anything**, so a missing snapshot on a
  second claim leaves the service up. A failure after the scale-down leaves the service at zero
  replicas, and *If the revert stops partway* below has the hand recovery.
- **Nothing runs it unattended.** No cron, unit or workflow calls it.
- **Passed through `volume_revert.py` on 2026-11-08**, on `speedtest-config`.

### If the revert stops partway

A multi-claim revert is not atomic. `tft-assistant` holds two claims, `tft-assistant-data` and
`tft-assistant-keep`, each claim reverts separately, and a failure on the second stops the script with
the first already reverted. The script stops with the workload at zero replicas and possibly one volume
still attached in maintenance mode. The error line starts with the claim it stopped on, and each claim
that finished has a `<claim>: reverted to <snapshot>` line above it. Every write below is
**operator-only**.

1. `kubectl -n longhorn-system get volumes.longhorn.io <vol> -o jsonpath='{.status.state}{"|"}{.spec.disableFrontend}'`
   for each of the service's volumes.
2. Any volume still attached with `disableFrontend: true` needs
   `POST {api}/v1/volumes/<vol>?action=detach {}` against **this node's own** longhorn-manager
   pod IP — the ClusterIP is a coin flip, see `scripts/renderer/template_filters/longhorn_manager.py`.
3. Decide per claim whether to finish the revert or to accept the volumes as they are. Reverting
   the remaining claims by hand is the same sequence the script runs.
4. Resume the service's Kustomizations to bring it back up. No local script applies a k8s
   workload. The apply that restores `replicas: 1` is Flux
   reconciling `<s>` after the operator resumes it, `<s>-snapshot` first. *Branch 1* above owns the whole
   order (suspend, revert, reset `prod`, resume) and the resume command.

**A timeout is not proof the revert did not happen.** The script's `API_TIMEOUT_S` bounds the
client, not the server: a `snapshotRevert` that timed out may still have been performed. Read the
volume's snapshot chain before retrying rather than assuming nothing changed — a revert applied
twice to the same snapshot is harmless, but a revert applied to a volume that already moved on is
not what the operator thinks they are doing.

A successful revert leaves nothing to clean up. A **failed** revert can leave `spec.disableFrontend` set,
because the detach is the last step.

#### The rules of a revert by hand

- **A revert needs the volume attached with `disableFrontend`.** Longhorn answers 500 to a revert
  on a volume with its frontend enabled, and on a detached one.
- **The attach and the detach both omit `attachmentID`.** An `attachmentID` on the attach alone makes the
  detach delete nothing and still return HTTP 200, which leaves the volume attached with its frontend
  disabled.
- **The wait for `detached` is the only check that the detach worked.** Never skip it.
- **A 200 from `snapshotRevert` means the engine performed the revert**, so no state check follows it.
- **The Longhorn API answers only from the node-local manager pod.** Its NetworkPolicy admits only pod
  selectors, so host traffic reaches no other.
- **A restart of the pod does not detach the volume.** Scale the workload to zero.

## A detached volume needs no attach of its own

Longhorn attaches a detached volume itself to take a snapshot. So a detached claim takes the Job's
ordinary path, and a snapshot that never reads ready fails the Job. The snapshot of a
never-attached volume deletes only once the volume attaches, or with its PVC. Nobody has measured how
long `readyToUse` takes against the Job's 120 s limit.

## The Job's opt-in and retention

### Which roles opt in

The set of roles that opt in is the table below. It is generated from each role's
`defaults/main.yml`, so it moves when a role declares or drops `k8s_autodeploy_snapshot_pvcs`.
A role that only mentions the name in a comment, as `observability` and `navidrome` do, is not
in it.

--8<-- "assets/generated/fragments/snapshot-optin.md"

An auto-deployable role with the `Recreate` and rendered-RWO-claim shape has to opt in. Any
other role opts in or stays out by its own choice: `n8n` opts in because its update migrates a
database one way, `authelia` opts in too, and `code-server` stays out. The other roles of that shape which did not opt in
carry the migration risk.

### The revert needs the newest two, and the third is from before the app's last update

`scripts/renderer/job_files/flux_snapshot.py:RETAIN_FLOOR` holds a floor of 3, whatever
`volume_snapshot_retain` says. A rollback takes its own snapshot and prunes before the revert
reads the chain. At that prune, the chain holds two snapshots that both matter: the one just
taken, and the earlier snapshot the revert needs. So the prune always keeps the newest two.
The third is the copy from before the app's last update, or the third newest when that copy is
one of the newest two. `k8s/roles/volume-snapshot/CLAUDE.md`, *One copy is from before the app's
last update*, has the rule. To list each copy with the app image it precedes:

```bash
kubectl -n longhorn-system get snapshots.longhorn.io --sort-by=.metadata.creationTimestamp \
  -o custom-columns='NAME:.metadata.name,IMAGE:.metadata.annotations.homelab/app-image' \
  | grep '^autodeploy-<tag>-'
```

**Consecutive runs at one role `digest8` add one snapshot to the window.** `scripts/renderer/job_files/flux_snapshot.py:covering` keeps the volume's
newest snapshot when it is ready and carries the `digest8` being deployed, so a run that only a
change to the Job's script or image started prunes nothing. A `digest8` can still appear twice:
a role that returns to an earlier revision takes a new snapshot, and so does a run that cannot
read the snapshot list. The per-run token gives that second snapshot its own name. Without it,
the name could belong to a CR that is `markRemoved` but not gone, which `create` never adopts.

**Known cost, not fixed here: renaming a service strands its old snapshots permanently.** The
prune selects on `autodeploy-<tag>-`, and `scripts/backup/longhorn_reap.py snapshots` — the
cluster-wide orphan reaper — skips any snapshot carrying no `RecurringJob` label, which every
`autodeploy-*` snapshot does by construction. Rename a service and its snapshots under the old
name become invisible to both the Job's prefix filter and the reaper: nothing prunes them,
nothing reaps them, and they pin their blocks against `filesystem trim` forever.

### A snapshot name stays under 64 bytes

Longhorn up to v1.12.1 refused to delete a Snapshot CR with a longer name. v1.13.1 fixed that
([longhorn#14563](https://github.com/longhorn/longhorn/issues/14563)).
`scripts/renderer/job_files/flux_snapshot.py:NAME_LIMIT` keeps the limit, which costs nothing.
