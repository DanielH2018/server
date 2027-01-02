# Upgrading Longhorn

Longhorn holds every PVC in the cluster, supports **no downgrade**, and since v1.5.0 supports
**only one minor version per hop**. So an upgrade is a ladder of discrete hops, each with its own
verification, not a single version bump.

The install path is Flux. The `longhorn` role vendors upstream's `deploy/longhorn.yaml` at the
pinned version, byte for byte, under `k8s/roles/longhorn/files/upstream/`, and the
`longhorn` Kustomization applies it. That is the same manifest upstream's supported upgrade path
applies for a minor bump. Everything below therefore goes through the merge of the pin — a hand-run
`kubectl apply` would deploy the same manifest while leaving the repo as a stale source of truth.

## The gate — before any hop

Upstream's own instruction is *"Always back up volumes before upgrading. If anything goes wrong,
you can restore the volume using the backup."* With no downgrade path, that is the whole safety net.

Each condition is a stop, not a checklist item. They run as one script, in order, and the exit
code names the first gate that refused (the shape `docs/recovery/upgrades/k3s-upgrade.md` set):

```bash
uv run python scripts/deploy_tools/runbook_gates.py longhorn-upgrade
```

Exit 0 means all three passed. Exit 1–3 is the gate that failed, and the script prints what it
found. Exit 69 means the cluster could not be asked. It runs from any host with the read-only
kubeconfig: gate 1 reads the restore drill's stamp from its ConfigMap, and a ConfigMap with no
`last-success` fails the gate.

**`land.sh` runs these gates at the merge.** Merging the pin is the upgrade (operator
ruling 2026-10-16), so `land.sh --arm-merge --await-merge` runs
`runbook_gates.py longhorn-upgrade` before it merges a PR that changes `k3s_longhorn_version`.
`scripts/deploy_tools/land_lib/pin_gate.py` owns the check. The pin is `k3s_longhorn_version` in
`k8s/roles/longhorn/defaults/main.yml`. Before the gates, it refuses in two cases:

- while `DEPLOY_HOLD` reads anything but `none`, empty and missing included;
- while (`last-good`, master tip] already holds a change to the pin, so a second bump never
  merges ahead of the first one's verification.

On a pass it posts the commit status `homelab/upgrade-gates` on the PR's head SHA. `promote`
requires that status, at most six hours old, before it applies the bump. A merge made any other way
skips the gate. For such a merge, `land.sh --regate <pr>` re-runs the gates and re-posts the status
without merging. A fix-forward bump after a failed bump is **operator-only**: the operator
merges it outside `land.sh`, runs `land.sh --regate <pr>` for it, then clears the hold with
`gh variable set DEPLOY_HOLD --body none -R DanielH2018/server`.

1. **Every backed-up volume has a good copy.** The gate judges this with backup health's own
   functions and limits. Each volume in a backup tier needs a completed backup within its tier's
   age limit, with no failed backup since and none still running. The limits are
   `k3s_longhorn_backup_max_age_hours` and `k3s_longhorn_weekly_backup_max_age_hours`. The gate
   also refuses a backup target that is missing, held by the break-glass annotation or marked
   unavailable, and a volume on a disarmed target. That mark comes from Longhorn's last read of
   the store, so it is as old as the target's `status.lastSyncedAt`.

    A restore must also have succeeded recently. A green backup job is not proof — on 2026-08-15
    a B2 Class-B cap denial surfaced as `cannot find volume.cfg in backupstore`, which reads as
    data loss. The daily drill's `last-success` stamp must be younger than
    `k3s_longhorn_restore_drill_max_age_days`, the same window backup health's check 7 pages
    on. The stamp is in the ConfigMap `longhorn-restore-drill-stamps`. A stale stamp means: fix the
    drill first, or run it by hand (**operator-only**), with the plain run of
    [Running the restore test by hand](../longhorn-disaster-recovery.md#running-the-restore-test-by-hand).

2. **Every volume accounted for.** Attached or detached, and healthy (an idle volume reports
   `unknown`). A volume mid-attach, `degraded` or `faulted` before the hop cannot be told apart
   from upgrade damage after it.
3. **Every engine on Longhorn's default image.** The one engine image in use must be the one the
   Longhorn setting `default-engine-image` names. The previous hop's engine image must hold zero
   references before the next hop starts — see step 4 of the procedure below for why.

## Per-hop procedure

1. **Bump and refresh.** Set `k3s_longhorn_version` in `k8s/roles/longhorn/defaults/main.yml`
   to the latest patch of the *next* minor. Never skip a minor. Then, in the same PR, refresh the
   vendored copy:
   ```bash
   uv run python scripts/dev/vendor_manifest.py longhorn
   ```
   The command fetches the file at the new version, writes it under
   `k8s/roles/longhorn/files/upstream/`, rewrites the pin's `fetched_url` and `sha256`, and
   prints each object the old file declared and the new one lacks. The tag renders `prune: false`,
   so an object that upstream removed stays live. Name each one in the PR body and say how it is
   removed (an **operator-only** delete).
2. **Re-sync the StorageClass.** Diff the new version's `longhorn-storageclass` ConfigMap, which sits in
   the vendored `longhorn.yaml`, against
   `k8s/roles/longhorn/files/patches/longhorn-storageclass.yaml`. Carry over any new
   parameters, and update the provenance in its header. **Never** paste `numberOfReplicas` back in —
   `default-replica-count` is the single source of truth.
   `tests/longhorn/test_longhorn_storageclass.py` fails if the parameter reappears, and
   fails if the patched class differs from upstream's in anything but that parameter. Apply the same
   diff to `nobackup_class` in `k8s/roles/longhorn/builder.py`.
3. **Merge through `land.sh`, on a Sunday after 05:00 UTC or on a Monday.** The merge is the apply.
   `livesync-data`, `n8n-data` and `code-server-workspace` hold work that exists nowhere else, and
   their weekly backup runs on Sunday at 04:30 UTC. On those two days it is under two days old. Keep
   clear of the weekly reboot. An urgent data fix does not wait for the day.
   Run the command the `land-after-merge` skill gives for this PR. `land.sh` runs
   the gates above, posts `homelab/upgrade-gates`, merges, and follows the merge until `promote`
   has applied it. The `longhorn` Kustomization renders `wait: true`, so Flux waits for every
   object it applies, the manager DaemonSet and the driver deployer among them, within the
   `ROLLOUT_TIMEOUT` in the role's `builder.py`. Then confirm the driver deployer, which
   the old play waited on:
   ```bash
   kubectl -n longhorn-system rollout status deploy/longhorn-driver-deployer --timeout=600s
   ```
   A new StorageClass parameter changes a field that Kubernetes treats as immutable. The manager
   does not necessarily replace a class whose ConfigMap changed. Before the next step, run the
   health gate:
   ```bash
   uv run python scripts/diagnostics/probe.py health longhorn
   ```
   After a healthy rollout, the gate compares the live `longhorn` class's parameters with the
   class in ConfigMap `longhorn-system/longhorn-storageclass`
   (`scripts/diagnostics/probe_lib/health_plumbing.py:longhorn_storageclass`). A match prints
   `StorageClass longhorn matches`. A mismatch exits 1 with the head line `longhorn: the
   plumbing check FAILED the gate after a healthy rollout` and a `FAILED:` line that names
   each parameter whose live and ConfigMap values differ. An exit 1 without that head line
   comes from the rollout or the alert plane, and the comparison may not have run. Exit 75
   means a read failed, which is no verdict. When the parameters differ, the fix is an **operator-only** delete of the class, which the
   manager recreates from the ConfigMap. Deleting a class is safe, because parameters are read
   at provision time only.
4. **Wait for the engines to follow the manager.** Upstream ships
   `concurrent-automatic-engine-upgrade-per-node-limit` at `0`, which leaves engines on the old
   image. This repo sets it to `3` (`k3s_longhorn_concurrent_engine_upgrade` in the `longhorn`
   role's defaults), so Longhorn upgrades the engines of healthy volumes by itself, three per
   node at a time. A read-only `kubectl -n longhorn-system get settings.longhorn.io
   concurrent-automatic-engine-upgrade-per-node-limit -o jsonpath='{.value}'` printed `3` on
   2026-10-22, and `tests/longhorn/test_engine_upgrade_limit_is_positive.py` fails a
   render that sets it to `0`. Wait until the previous engine image holds zero references
   before starting the next hop, because otherwise engine lag compounds across hops. To find
   the previous image's name, list the images; then wait on its reference count:
   ```bash
   kubectl -n longhorn-system get engineimages.longhorn.io
   cc-wait k8s-field -n longhorn-system engineimages.longhorn.io/<ei-previous> \
     '{.status.refCount}' --equals 0
   ```
   Longhorn skips a degraded volume, so a volume that stays on the old image needs its own
   look before the next hop.

   **The old instance managers outlive the engine upgrade.** A live upgrade starts the new
   replica processes in a new instance manager, but the new engine process stays in the old one
   until its volume detaches
   ([upstream's page](https://longhorn.io/docs/1.13.1/deploy/upgrade/instance-manager-pods-during-upgrade/)).
   So a node runs two instance managers until every volume attached there has detached once,
   which the weekly reboot does. A fix in the engine is live after this step. A fix in the
   instance manager is live only once the old pod is gone. To list the pods and their images, run:
   ```bash
   kubectl -n longhorn-system get instancemanagers.longhorn.io \
     -o custom-columns=NAME:.metadata.name,NODE:.spec.nodeID,IMAGE:.spec.image
   ```

5. **Verify** before declaring the hop done: every volume healthy, the StorageClass still carries no
   `numberOfReplicas`, and `default-replica-count` still reads its expected value.

## Lessons from the ladder

The ladder from v1.7.2 to v1.12.1 is walked, and v1.12.1 to v1.13.0 is the first hop taken
through Flux. `k3s_longhorn_version` records where it stands. Four lessons carry to the next hop:

- **StorageClass parameters are immutable.** Kubernetes forbids updating `parameters` on an
  existing StorageClass, so an apply of the class itself fails when a release adds one (v1.8
  added `backupTargetName`). The manager creates the class from the ConfigMap. Step 3 above says what to do when the live
  class differs. Deleting is safe, because parameters are read at provision time only.
- **The manager manifest and the Settings apply in the same revision.** A removed or renamed
  setting fails to apply after the new version is live (v1.8 moved backup-target configuration
  from settings to `backuptargets.longhorn.io`). Remove or rename the Setting in the `longhorn`
  role's `builder.py` (`settings`) and land that, because Flux owns the object and reverts a
  hand edit.
- **Check the backup targets after a hop, not only the manager.** The `longhorn-backup`
  Kustomization owns the targets and the RecurringJobs. `probe.py health longhorn-backup` reads
  each target's `status.available`.
- **A snapshot from before 2026-12-23 22:43 UTC can have holes.** Longhorn before v1.13.1 could lose
  blocks in both copies of a volume at once
  ([#13268](https://github.com/DanielH2018/server/issues/13268)), so equal copies prove nothing. Do
  not revert to such a snapshot without a check of the app's database afterwards. Prefer a backup,
  except for `lidarr-config`, which has only Lidarr's own zip files. Delete this item once no such
  snapshot is left.
- **Read the release notes for image and Kubernetes floors.** v1.10 fully qualified image
  refs, so every node re-pulls and shows a transient `ImagePullBackOff`. v1.11 requires
  Kubernetes ≥ v1.34, and v1.13 keeps that floor for its CSI external-provisioner v6.3.0.
  v1.13 also adds the `longhorn-global-manager` Deployment, three replicas with a preferred
  (not required) anti-affinity. The role's `longhorn-global-manager.yaml` patch cuts it to two,
  one per node, and gives it a memory request.

- **The manager DaemonSet rolls one pod at a time**. Upstream ships
  `maxUnavailable: 100%`, and the role's `longhorn-manager-update-strategy.yaml` patch sets
  `1`. The manager pods serve the admission webhook that every claim's dry run calls. On
  the v1.13.0 hop both pods went down at once, and four claim-holding tags posted `failure`
  for two minutes. The patch header has the evidence that 100% is not needed for an upgrade.
  A new manager turns Ready before it waits for the old pods to go, so a hop cannot stall
  with one pod down. The cost is that a hop runs the old and new webhooks side by side for
  one pod's start.

- **Check whether the release lets the detach policy go.** `longhorn-detach-after-unmount` stands in
  for a check that longhorn-manager v1.13.1 lacks. Look in the release notes for
  [longhorn issue 14183](https://github.com/longhorn/longhorn/issues/14183) or
  [14838](https://github.com/longhorn/longhorn/issues/14838). If either is listed, remove the policy
  after the hop is verified, by the longhorn role's `CLAUDE.md`. Until then it does no harm. Delete
  this item with the policy.

### Expected-red node conditions

Two node-CR conditions read `False` here and neither is an upgrade failure:

- **`Multipathd=False`** — long-standing. `multipathd` runs, and the host package keeps it off
  Longhorn's devices with `/etc/multipath/conf.d/50-homelab-longhorn.conf`. Longhorn flags the daemon's presence regardless.
- **`KernelModulesLoaded=False`** — a node condition added in v1.10. It reports `dm_crypt`
  missing, which is only required for **encrypted** volumes. Nothing here uses volume
  encryption, so this is informational. It would become real if an encrypted StorageClass were
  ever added.

Check `Ready` for the actual health signal; the other conditions are advisory.

## Staying current afterwards

Renovate tracks the pin (`renovate.json`, the annotation manager for
`k8s/roles/longhorn/defaults/main.yml`) with `automerge: false`, in a `Longhorn (manual — …)`
group of its own that names the merge gate above. Land its PR through `land.sh`. A Renovate PR that jumps
more than one minor is not directly mergeable, because Longhorn supports one minor per hop.
Treat that PR as the signal to take the next minor through the per-hop procedure above. A PR
for the next minor or a patch is directly actionable through that procedure, after its manual half:
the refresh in step 1 and the class re-sync in step 2, which Renovate cannot do.
