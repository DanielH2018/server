# longhorn-restore-drill — the restore drill's own Flux tag and its stamp ConfigMap

The tag that holds the nightly restore drill's cluster objects: the empty ConfigMap
`longhorn-restore-drill-stamps` (`k8s/roles/longhorn-restore-drill/templates/stamps-configmap.yaml.j2`),
the script ConfigMap, the CronJob, the ServiceAccount, the RBAC and the admission policy that
narrows it. The CronJob's `suspend` is
`false`
(`tests/longhorn/test_longhorn_restore_drill_deadline.py::test_the_cronjob_is_unsuspended_and_never_overlaps`),
and the *Mode* bullet below says why.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=longhorn-restore-drill` gates the
  rollout
- **Images:** `alpine/k8s` (`longhorn_restore_drill_runner_image`), `python`
  (`k3s_longhorn_restore_drill_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claim:** `${DRILL}` (no declared tier (runtime claim named by a shell variable))
<!-- /generated_from -->

- **Flux applies it**, as a tag of its own with `depends_on: [longhorn]`. The drill's objects
  live in `homelab`, which the disaster-recovery order creates after `longhorn`, so they never
  move into the `longhorn` tag
  (`tests/k8s/flux/test_step6_tags_render_into_created_namespaces.py`). The tag renders no
  Namespace.
- **Keep both annotations on the stamp ConfigMap**, `ssa: IfNotPresent` and `prune: disabled`,
  so Flux never reverts or prunes the drill's stamps. Deleting the ConfigMap is
  **operator-only**.
- **Keep `longhorn_drill_namespace` equal to `k3s_longhorn_restore_drill_namespace`.**

`docs/recovery/drills/longhorn-restore-drill-record.md` holds the full text of each section
below, with the tests that enforce it.

## What the drill is and what it writes (the autonomous-role contract)

The CronJob `longhorn-restore-drill` (`templates/cronjob.yaml.j2`) runs
`templates/longhorn-restore-drill.sh.j2` at 04:10 UTC. It restores the newest backup of ONE
volume into a NEW volume, checks the data in a throwaway pod, and tears everything down.

- **Scope.** It creates and deletes only objects named `restore-drill-<pvc>`, sweeps older
  `restore-drill-` leftovers, and patches the stamp ConfigMap. It never touches the live
  volume. `templates/rbac.yaml.j2` grants exactly the calls the script makes.
- **Mode.** `suspend` in `templates/cronjob.yaml.j2` is the lever, and it is `false`. The
  CronJob is the only runner. Setting `suspend: true` again is the first step of any revert
  that restores the host cron, because two runners tear down each other's restore.
- **Abort valves.** `activeDeadlineSeconds` is the restore timeout plus the probe's 300-second
  bound plus a 600-second margin, and SIGTERM runs `cleanup` through the TERM trap.
- **Hand runs are operator-only.** A pinned run stamps `success.<pvc>` and not `last-success`.
- **Next-run review.** Before widening scope, read the last week of pod logs for the retries
  and the `FAIL:` lines.

## An admission policy narrows the drill's writes; a test evaluates its CEL

- **A new write in the script needs a matching clause in `templates/admission-policy.yaml.j2`.**
  The policy refuses any PV, Volume, claim or pod write by the drill's ServiceAccount that is
  not the shape the script creates, because RBAC cannot match a name prefix.
- **Keep the CEL to what cel-rust and cel-go evaluate alike:** `has`, `all`, `in`,
  `startsWith`, `==`, list `+` and the ternary operator. The tests evaluate it with
  `tests/_admission_cel.py` but do not type-check it; only an operator-run server-side dry run
  does.

## A SIGKILL leaves leftovers; a stuck one blocks every nightly drill

- **The next run sweeps each leftover older than the deadline plus grace**, and logs a
  `SWEPT:` line. A delete that fails keeps the Volume and fails the run, so a stuck leftover
  blocks every nightly drill until someone removes it.
- **The drill's Volume stays in the `no-backup` group**, so a leftover is never backed up.

## Three bounds: operator pin, empty-restore waiver, one retry

- **An operator pin, an empty-restore waiver with a size ceiling and one retry per failure
  bound the drill.** `docs/hosts/k3s-node-plane-crons-and-incidents.md` derives them, and a
  test holds each.

## The schedule is the post-deploy gate; no gate Job runs a restore

- **Never add a `flux_cronjob_gates` copy of the drill.** A copy would run a real restore
  beside the scheduled one. The CronJob's `homelab/gate: schedule` makes
  `probe.py health longhorn-restore-drill` read the newest firing.

## The probe checks every SQLite file and Postgres directory

- **Every SQLite file must pass `PRAGMA integrity_check`, and every Postgres data directory
  must start and answer a `pg_class` query**, or the run fails before the success stamps.
- **The `postgres` probe container runs `airflow_k8s_postgres_image`**, so an Airflow
  Postgres major upgrade moves the drill with it.
- **The scratch emptyDir's `sizeLimit` is `k3s_longhorn_restore_drill_max_actual_bytes`**,
  so a copied database always fits.

## Required evidence is the pod log; the runner image is BusyBox

- **Read the verdict lines with `probe.py loki-query '{container="longhorn-restore-drill"}'`.**
  Compare `probe=<n>s` against the 300-second bound before raising it. Backup health's checks
  7 and 8 read the stamps, so a drill that stops running pages through the stamp.
- **The runner image's `mktemp`, `date`, `sort` and `stat` are BusyBox applets.** Write the
  script for BusyBox; the script tests run inside that digest.

## The drill's keys live in defaults/main.yml; the census names its ConfigMap and CronJob

- **The `k3s_longhorn_restore_drill_*` keys and their `DECIDED:` markers live in
  `defaults/main.yml`**, because a host package renders without a k8s role's defaults.
- **`scripts/deploy_tools/bundle_census.py:NAMED_MEMBERS` lists the ConfigMap and the
  CronJob**, so a render that drops either fails `promote.py check-bundle`.
