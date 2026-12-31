# Longhorn Disaster Recovery

Recover the cluster's PVC state when **daniel-box is gone** (dead disk, lost host,
total-loss event). Every backed-up volume has one off-site copy. A small daily set is in
Cloudflare R2, and the rest are backed up weekly to Backblaze B2, under
`s3://daniel-server-kopia@us-east-005/longhorn`. The credentials for both are encrypted in this
repo. The age keys that decrypt them have copies off the hosts, so a restore still works after
every host is lost.

**If daniel-server survives, do not start here.** Its disk holds a copy of the volumes, usually
newer than the backup, and some volumes have no backup at all. Follow
[daniel-box is dead, daniel-server survives](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives):
restore the etcd snapshot, rejoin daniel-server, read its replicas, and come back to this page
only for a volume with no usable copy there.

When one app lost or corrupted its data and the cluster is otherwise healthy, use
[Restoring one claim on a healthy cluster](#restoring-one-claim-on-a-healthy-cluster) instead of
the total-loss procedure.

## Two targets: B2 is the default, R2 holds the crown jewels

There are **two** backup targets, and a restore has to know
which one holds the volume it wants. Routing is per-volume, via `spec.backupTargetName`:

| Target | Longhorn name | Holds | Credential Secret | Rendered from |
|---|---|---|---|---|
| Backblaze B2 | `default` | everything not listed below (weekly, a different set each weekday) | `longhorn-b2` | `longhorn_b2_key_id` / `longhorn_b2_application_key` |
| Cloudflare R2 | `r2` | the daily tier, listed below | `longhorn-r2` | `r2_access_key_id` / `r2_secret_access_key` / `r2_account_id` |

The R2 set is `k3s_longhorn_r2_volumes`. The generated tier table in *What is and isn't in
the backupstore* lists its members, so this section names none.
The `longhorn-reconcile` role derives the set from the
`backup_claims` of every `home-critical` entry (tier `home-edge` or `home-automation`) in
`containers_list`, then every entry's `r2_backup_claims`, so a change to the set is an edit
to those entries. Its hourly CronJob sets each Volume's `spec.backupTargetName` from the set.
The daily tier holds the TLS material every route depends on, the SSO store behind every
authenticated route, the home-automation stores that are slow to rebuild by hand, the
leftover volume of the retired Vaultwarden app, n8n's workflow export, and the Airflow warehouse, the only copy of the daily
history its sources have dropped. The [Daily Backups to R2, Weekly to B2](../adr/0007-backup-tiering-r2-daily-b2-weekly.md) record lists each addition. These volumes are in R2 only, so a B2 account failure (cap,
billing, key revocation) does not take them with it.

To list what is actually routed where, rather than trusting this table:

```bash
kubectl -n longhorn-system get volumes.longhorn.io \
  -o custom-columns=VOL:.metadata.name,PVC:.status.kubernetesStatus.pvcName,TARGET:.spec.backupTargetName
```

Arming is independent per target (`k3s_longhorn_backup_armed`, `k3s_longhorn_r2_armed`, both in
the `longhorn-backup` role's defaults and applied by Flux), and step 3's cap caveat applies to B2 only — R2's free tier has no transaction cap, and its
own headroom is watched by monitor-bridge's `r2_usage` check.

A disarm does not turn the backup-health monitor red. The reader takes each target's arm
state from its live `spec.backupTargetURL`, so a target blanked by the flag reads as disarmed.
The verdict says `DISARMED: <target> (<n> volume(s) not checked)`, which names what the disarm
suppresses. A failed read of the target list, or a list without `default` or `r2`, reads as a
problem and never as a disarm.

A URL blanked by hand while the flag says armed does not read as a disarm. Flux's next apply of
the `longhorn-backup` tag restores the URL, so only a target that carries
`kustomize.toolkit.fluxcd.io/reconcile=disabled` can stay blank against git. The reader reports a
target that carries the annotation as a problem, and the monitor stays red until step 4 of the
BackupTarget break-glass (`docs/recovery/break-glass.md`) removes it. `probe.py health longhorn-backup`
reads each target's `status.available`, skips a disarmed target, and fails when no target is
named `default`.

## The off-site recovery kit

Recovery has three independent legs: **B2 and R2** hold the data, an **out-of-band age key**
decrypts the secrets, and **GitHub** holds the only off-site copy of the encrypted
secrets, every role and every host package. The age key alone can't reconstruct the secrets, so a
simultaneous loss of the hosts *and* the GitHub repo would strand the B2 credentials.
Close that leg by keeping the kit off-site: a repo bundle, refreshed after a secret changes,
with the `claude` issue register and Claude's memory notes beside it. The age key is kept
outside the lab too, apart from the kit, as item 1 of [the recovery kit](break-glass.md)
says. Run the block on daniel-box, which holds the notes:

```bash
git bundle create "homelab-$(date +%F).bundle" --all
uv run python scripts/dev/findings.py export --out "homelab-register-$(date +%F).json"
(umask 077 && tar -czf "homelab-memory-$(date +%F).tar.gz" "$HOME"/.claude/projects/*/memory)
uv run python scripts/secrets_mgmt/recovery_kit.py record   # then commit secrets/recovery_kit.yml
# recover: git clone homelab-YYYY-MM-DD.bundle server
#   then, operator-only: sops -d needs the recovery age key, and prints every secret
```

`recovery_kit.py record` writes the refresh date to `secrets/recovery_kit.yml`, the only
record of the kit's age. The daily secret-rotation audit on daniel-box runs
`recovery_kit.py check`, which reads down when the stamp is missing or older than
`MAX_AGE_DAYS` in `scripts/secrets_mgmt/recovery_kit.py`.
`uv run python scripts/secrets_mgmt/recovery_kit.py check` prints which condition failed: a
stamp that is missing, unreadable, dated after today, or older than `MAX_AGE_DAYS`. The audit writes that verdict to
its own `recovery-kit` check, and `CheckFailed` fires on it. The kit's verdict stays out
of the secret-rotation audit's, so a stale kit cannot hide an overdue secret. A fresh `record`
clears the alert at the next daily audit run. No CI check reads the stamp's age, so an old
kit never turns a PR red.

Every secret inside the bundle stays SOPS-encrypted — useless without the age key — so the
bundle is no more sensitive than the GitHub repo; the age key is the part to protect.

The register export exists because a bundle carries git history only. Every refuted and
accepted finding lives in a GitHub issue, and losing GitHub would lose those rulings, so the
next review would re-file them. The export holds every `claude` issue in every state with
its body, comments, labels and closing PRs. It reads the register in `created:` date slices
because gh's label-filtered list stops at 1000 issues; a slice that reaches the cap is split
in half, and a single day at the cap fails the export rather than writing a short file. It
takes about a minute per 1000 issues.

Claude's memory notes exist only on the lab's hosts, so the kit carries the `memory` folder of
every project under `~/.claude/projects`. The `umask` makes the archive readable by its owner
only. The archive belongs in the kit only: the notes are private, so never commit it or attach it
to an issue, and delete the local file once the kit holds it. To put the notes back on a rebuilt
daniel-box, run this as `ubuntu`, before the first Claude session there writes notes of its own.
It overwrites a note of the same name:

```bash
tar -C / -xzf homelab-memory-YYYY-MM-DD.tar.gz
```

## The external dead-man's switch

The one backstop for a total in-house monitoring death is the external UptimeRobot monitor
**`Auth Health`**, a case-sensitive keyword monitor that requires `"status":"OK"` from
`https://auth.daniel-hunter.com/api/health`. UptimeRobot is an external SaaS that no IaC
manages, so [`uptime-robot-monitors.md`](../monitoring/alerting/uptime-robot-monitors.md) is its audit trail: it
holds the monitor ids, why this target replaced the earlier one, and the residual that
remains.

## What is and isn't in the backupstore

Tiering is deliberate — see [`longhorn-backup-tiering.md`](../adr/background/longhorn-backup-tiering.md) for
the per-volume map and each exclusion's rationale:

<!-- Generated from the longhorn-reconcile role's tier lists and the longhorn-backup role's schedules; edit those. -->
--8<-- "assets/generated/fragments/longhorn-tiers.md"

- **Daily tier** (the R2 volumes): day-old at worst.
- **Weekly tier** (the B2 volumes, weekday-sharded since 2026-08-16): up to a week
  old, each volume on its own weekday (~3/day — B2's 2,500/day transaction caps couldn't
  absorb a batch). Acceptable by design — configs, largely regenerable.
  A volume added to the tier recently holds fewer recovery points than the retain until it
  has run that many weeks.
- **No-backup** (the listed volumes plus every `longhorn-nobackup` PV): rebuilt, not
  restored. The notable rebuild paths:
  Pi-hole (`pihole -g` rebuilds gravity; config is rendered from the repo), `vault-mcp` (syncs
  again from `livesync`, but only with both of its volumes empty: see
  `k8s/roles/vault-mcp/CLAUDE.md`), registry/caches/TSDBs (repopulate on use).
- **`livesync-data` is backed up to B2 every Sunday.** It is the CouchDB store behind Obsidian
  LiveSync. Without a usable backup, run *Rebuild everything* from a client, because every Obsidian
  device holds the whole vault as markdown.
- **The media library has no backup.** `media-data` is not a Longhorn volume, so the tier
  table above does not list it. The `media-volume` role declares it as a local
  PersistentVolume at `/srv/media` on daniel-box's root disk, and no job copies that directory
  off the host. Losing the disk loses the library, and nothing fetches it again by itself:
  [After the restore, by hand](#after-the-restore-by-hand) has the steps. Single songs picked
  by hand do not come back, but the restored Navidrome still lists their names.
- Restores are **crash-consistent** block snapshots: SQLite DBs recover as-of-last-
  checkpoint via their own journal.

## Procedure (fresh host, total loss)

1. **Base OS + SOPS onboarding**: follow
   [Rebuilding a cluster node](../deploy/host-packages.md#rebuilding-a-cluster-node) in
   `docs/deploy/host-packages.md`, which installs the host package and lists what the packages do not
   hold yet. Without the old node's age key, the script's step 3 creates a fresh one. For
   daniel-box, *Re-keying a rebuilt daniel-box* in
   [the break-glass doc](break-glass.md#re-keying-a-rebuilt-daniel-box) names every rule and file
   the fresh key joins, and uses the off-box recovery key. For daniel-server, the fresh key joins
   only its own host file, as kit item 11 in the same doc says.
2. **Cluster bring-up and Flux**: follow [Bootstrapping Flux on a rebuilt cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster) in
   `docs/deploy/flux-deploy-plane.md`. That section owns the bring-up and DR order: k3s bring-up,
   the Flux install, the plumbing tags, steps 3 and 4 below as its steps 7 and 8, and the root
   Kustomization last, which provisions every PVC. The Flux-owned plumbing tags install what
   the bring-up used to: the Kustomization `metallb` installs MetalLB and its address pool,
   `coredns` takes CoreDNS over from k3s's bundled add-on, `longhorn` installs Longhorn with
   its Settings and the `longhorn` StorageClass, and `longhorn-backup` creates both backup
   targets, their credential Secrets (`longhorn-b2`, `longhorn-r2`, substituted from
   `homelab-cluster-vars`) and the RecurringJobs. The arm flags `k3s_longhorn_backup_armed`
   and `k3s_longhorn_r2_armed` are tracked in `longhorn-backup`'s defaults. Both must be
   `true` in the render at `prod`: the volumes in the daily tier restore from the R2 target,
   so a B2-only bring-up leaves them with nothing to restore from. The bootstrap
   section's step 1 checks them.
3. **Wait for the backupstore sync** — `sudo .venv/bin/python -B scripts/diagnostics/probe.py health longhorn-backup`
   reports both targets available (it skips a target disarmed on purpose and fails when no
   target is named `default`), then Backup CRs appear. To wait for one target to read
   available, run its command: `default` first, then `r2`. Each command exits 0 once its
   target reads `true`, and non-zero when the timeout passes:

    ```bash
    sudo k3s kubectl -n longhorn-system wait backuptargets.longhorn.io/default \
      --for=jsonpath='{.status.available}'=true --timeout=600s
    sudo k3s kubectl -n longhorn-system wait backuptargets.longhorn.io/r2 \
      --for=jsonpath='{.status.available}'=true --timeout=600s
    ```

    **A new target syncs once by itself** when it becomes available. To check it, list the
    backup volumes. The list must name both targets:

    ```bash
    kubectl -n longhorn-system get backupvolumes.longhorn.io \
      -o custom-columns=VOLUME:.spec.volumeName,TARGET:.spec.backupTargetName
    ```

    Nothing syncs after that, because the poll interval is `0`
    (`k3s_longhorn_backupstore_poll_interval`; even a 1h interval exhausted B2's Class-B cap).
    **To force a sync**, set the target's sync time to now, and repeat it for `r2`. Run it once
    per target, because each sync spends B2 calls:

    ```bash
    sudo k3s kubectl -n longhorn-system patch backuptargets.longhorn.io/default --type merge \
      -p "{\"spec\":{\"syncRequestedAt\":\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\"}}"
    ```

    Mind the B2 transaction caps: a full-restore day is exactly when the cap can bite
    again, and the storm ratchet is documented in
    [`b2-transaction-cap-monitoring-gaps.md`](../archive/b2-transaction-cap-monitoring-gaps.md).

    **A cap denial does NOT surface as a 403 here.** B2 has a daily cap on download bandwidth and one
    on Class B transactions, and either one refuses every read. The denied metadata read arrives as
    `cannot find backupstore/volumes/…/volume.cfg in backupstore` — which reads exactly like the backup is
    missing, that is, like data loss, at the worst possible moment. That is what the first
    drill hit (below). If you see it, check the caps in the B2 console **before**
    concluding anything about the backup: stop, blank the target (a
    `k3s_longhorn_backup_armed: false` PR, or the BackupTarget break-glass in
    `docs/recovery/break-glass.md` when the PR cannot reach the cluster), and resume after the 00:00 UTC
    reset.

4. **Restore volumes BEFORE the root exists** — the root Kustomization would provision fresh
    empty PVCs under the same names. Before the first restore, run the gates: both targets
    armed and available, a `BackupVolume` on each (the sync happened), and no backed-up PVC
    name already bound to an empty volume. They run as one script, in order, and the exit code
    names the first gate that refused (the shape `docs/recovery/upgrades/k3s-upgrade.md` set):

    ```bash
    sudo .venv/bin/python -B scripts/deploy_tools/runbook_gates.py longhorn-dr
    ```

    Exit 0 means all three passed; exit 1–3 is the gate that failed, and the script prints
    what it found. Exit 3 on a cluster that already carries the volumes is the right answer:
    this runbook is for a cluster that has lost them. The B2 cap is not something the script
    can see — a cap denial reads as step 3's `volume.cfg` message, and the gates stop on the
    sync rather than on the cap.

    Restore from the target that holds each volume (the
    tier table above); in the Longhorn UI the backups are listed per target, so the R2
    volumes do not appear under `default`. A volume that moved from B2 to R2 can leave an
    empty BackupVolume of the same name on `default`. An empty
    BackupVolume there is not data loss: restore that volume from `r2`. In the UI (or per-backup `Volume` CRs with
    `spec.fromBackup`): restore each backed-up volume under its original PV name, then use
    Longhorn's **Create PV/PVC** with the original namespace/PVC names
    (`homelab/<pvc-name>` — the names in `longhorn-backup-tiering.md`'s table).

    **Restore each B2 volume with one replica, in the order below.** B2's daily download cap bounds
    this step. Longhorn downloads the backup once for each replica
    (`RestoreBackup` in longhorn-engine's `pkg/sync/backup.go`), so the default of two replicas
    spends the cap twice. On 2026-12-30, one replica of every B2 volume came to about 3 GB. On
    2026-12-26 a day that downloaded 0.96 GB passed, and on 2026-12-27 a day that downloaded about
    1.3 GB met the cap. Plan on 1 GB a day, so three to four days:

    1. Restore every R2 volume first. R2 has no download cap.
    1. Create their PVs and claims, and read both classes back (below). Then start the core apps
       by step 8 of
       [Bootstrapping Flux on a rebuilt cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster).
       DNS, sign-in and Home Assistant then work while the B2 restores run.
    1. Over the first B2 day or two, restore the small volumes: every weekly volume except the three
        below.
    1. Then restore `navidrome-data` on one day, and `karakeep-data` with `jellyfin-config` on
        another.

    **The cap is a choice, not a fixed limit.** The B2 account has no payment card, by the
    operator's ruling. Backblaze's documentation says that an account with a card can raise its caps
    on the *Caps & Alerts* page, in force within about 10 minutes. Nobody has tried it. On the day
    of a total loss, the operator can weigh that against the wait.

    **Create each volume's PV and claim right after its restore.** `longhorn-reconcile` sorts a
    volume by its claim. A volume that has none at 03:30 UTC is backed up with the daily group.

    Nobody has run a full restore. The total is an estimate from what the restore drills and the
    weekly backups moved, and it grows as snapshots keep deleted data.

    **Longhorn's pages restore many volumes at once**, so each round of the order above takes two
    dialogs:

    1. On the *Backup* page, select the round's volumes and choose *Restore Latest Backup*. The
        dialog fills in each volume's original name, backup and block size. Set the replica count
        to 1 and press *Apply All*, which sets it on every volume of the round.
    1. Once they are restored, select them on the *Volume* page and choose *Create PV/PVC* with
        *Use Previous PVC*. The dialog has one class field for the whole round.

    **Type `longhorn` into the StorageClassName field of the dialog.** Every claim on a backup
    tier renders `longhorn`, and
    `tests/longhorn/test_every_longhorn_pvc_has_a_tier.py::test_every_backed_up_claim_is_on_longhorn_or_mid_cutover`
    fails a render that breaks this. The one exception is a claim whose role was suspended
    mid-cutover. For that claim, use the `storage_class` of its `k8s_claims` entry in the
    role's `defaults/main.yml`. Longhorn fills a blank field with the class the backup
    recorded from its source claim. When it cannot find that record, it falls back to its
    `default-longhorn-static-storage-class` Setting, which is `longhorn-static`. A claim's
    class is immutable, so a claim created as `longhorn-static` makes Flux's apply of the
    rendered claim fail at step 5, and its Kustomization stays unready. Longhorn copies the
    PV's class onto the claim, so the one field sets both.

    Before step 5, read back both classes for each restored claim:

    ```bash
    sudo k3s kubectl -n homelab get pvc <pvc-name> \
      -o jsonpath='{.spec.storageClassName} {.spec.volumeName}{"\n"}'
    sudo k3s kubectl get pv <pv-name> \
      -o jsonpath='{.spec.storageClassName} {.spec.persistentVolumeReclaimPolicy}{"\n"}'
    ```

    Both classes must be the claim's rendered class. If either reads `longhorn-static`,
    replace the pair before you apply the root:

    1. Confirm the PV's reclaim policy reads `Retain`. Longhorn's Create PV writes `Retain`,
        but a PV with `Delete` takes the restored volume with it when its claim goes. If it
        reads `Delete`, patch it first:

        ```bash
        sudo k3s kubectl patch pv <pv-name> -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
        ```

    1. Delete the claim, then the PV. The restored Longhorn volume stays, detached:

        ```bash
        sudo k3s kubectl -n homelab delete pvc <pvc-name>
        sudo k3s kubectl delete pv <pv-name>
        ```

    1. Run **Create PV/PVC** on the volume again, and this time type the class into the
        StorageClassName field. A blank field gives `longhorn-static` a second time.
    1. Read both classes back again.

    A restore by `Volume` CR can skip the dialog entirely. Take the three manifests in
    [Copying data back from a backup](#copying-data-back-from-a-backup). Use the volume's original
    name, the claim's own name and the rendered class in them, and leave out the `no-backup` label.

    **Do not restore etcd as well.** With both servers gone, no volume copy survives for a snapshot
    to name, and the repo declares every object the restore needs. A snapshot restored first would
    bind each claim to a volume that no longer exists. To look up an object that the repo does not
    declare, open a snapshot later, in a throwaway guest.

5. **Apply the root**: first copy the vault folder on each Obsidian device, because the root
    starts LiveSync. Then return to step 9 of [Bootstrapping Flux on a rebuilt cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster). The root
    applies every Kustomization at `prod`. Workloads bind the existing PVCs; no-backup volumes
    provision empty and rebuild per the list above. Once a restored B2 volume is attached to its
    running app, set its replica count to 2 in the Longhorn UI (*Update Replicas Count*).
    Longhorn copies the second replica over the LAN.

6. **Verify**: `uv run python scripts/diagnostics/probe.py targets` and `health <svc>` for the
    restored tier; `probe.py ha verify-automations` for HA; `probe.py monitors` stops listing
    firing alerts as services come up. Then work through *After the restore, by hand*.

## After the restore, by hand

Every step is **operator-only**. Nobody has run this list.

1. **Access you had removed.** An older copy also restores devices, sessions and passwords
   removed since. Repeat those removals, the main VPN first
   ([A Lost Phone or Computer](lost-device.md)).
1. **Films and shows**, when `/srv/media` was lost. Sonarr imports new episodes by itself, and
   after the first one it stops monitoring the episodes it finds gone. So start as soon as the
   `configarr-verify` Kustomization reads Ready, and finish before 04:30 local, when Configarr
   writes the setting back.
    1. In Sonarr, open Settings, Media Management, and turn off `Unmonitor Deleted Episodes`.
    1. On daniel-box, as `ubuntu`, run `mkdir /srv/media/media/tv/restore`. Sonarr does not
       scan an empty library.
    1. In Sonarr, open Series and choose *Update All*. When it finishes, open Wanted, Missing
       and choose *Search All*. Then turn the setting on again.
    1. In Radarr, search for each missing film you want.
    1. The `jellyfin-verify` Job fails until one `.mkv` is under `/srv/media/media/tv`, and
       Flux [does not re-run a failed verify
       Job](drills/volume-snapshot-drills.md#a-verify-job-that-failed-for-an-environmental-reason).
       Once one episode has imported, remove the empty `tv/restore` folder. Find the Job with
       `kubectl -n homelab get jobs | grep jellyfin-verify` and delete it with
       `sudo k3s kubectl -n homelab delete job <job>`. Once every status reads `success`, clear
       the hold.
1. **Music.** Lidarr starts empty, because `lidarr-config` has no backup. Load the newest zip in the
   restored `lidarr-backups` (`k8s/roles/lidarr/CLAUDE.md`, *B2 stores Lidarr's own weekly
   zip*). Do it within about 20 days: Lidarr deletes a zip 28 days after the zip's own date.
1. **Songs picked by hand.** The restored `navidrome-data` still lists them. Sign in to Navidrome
   as admin, open Settings, *Missing Files*, and export the list before you download anything.
   Never press *Remove* there first, because it deletes the list. Nobody has tried this. The page's
   content comes from Navidrome's source.
1. **Bookmark search** finds nothing until a reindex (`k8s/roles/karakeep/CLAUDE.md`,
   *Meilisearch recovers by a reindex that only the operator can start*).
1. **n8n workflows.** The first start exports the restored database over the restored
   `n8n-export` files. If you edited a workflow after the `n8n-data` backup you restored, take
   it from the last `n8n-export` backup dated before the loss
   ([Copying data back from a backup](#copying-data-back-from-a-backup)), and import it in n8n.
1. **Notes.** Open each Obsidian device once, let it sync, and compare a recent note with your
   copy. PouchDB's code suggests that a device sends its newer notes again, which is inferred and
   not drilled. If one is missing, run *Rebuild everything* from the freshest device, which
   can drop notes that only another device has.

## Does daniel-server hold a usable copy?

Answer this for each `faulted` volume before you delete it, because the delete also removes the
copy on daniel-server's disk. The commands in steps 1 to 3 are read-only. Nobody has run this
check after a real loss of daniel-box, so when a step is unclear, keep the volume.

1. Confirm that daniel-server is back. READY must read `True`. Until it does, no answer below
   counts, and no volume may be deleted:

    ```bash
    kubectl -n longhorn-system get nodes.longhorn.io daniel-server
    ```

1. List the volume's copies on daniel-server:

    ```bash
    kubectl -n longhorn-system get replicas.longhorn.io \
      -l longhornvolume=<vol>,longhornnode=daniel-server \
      -o custom-columns=REPLICA:.metadata.name,LAST_HEALTHY:.spec.lastHealthyAt,FAILED:.spec.failedAt,DIR:.spec.dataDirectoryName
    ```

    - **A row with a time under LAST_HEALTHY is a copy to keep.** A time under FAILED does not
      mean that the data is gone. A cold start fails every replica of every attached volume, and
      Longhorn then salvages them (*After a whole-cluster cold start*, below). Give the automatic
      salvage time to run. If the volume stays `faulted`, use *Salvage* on it in the Longhorn UI
      (**operator-only**).
    - **A row with no time under LAST_HEALTHY** is a replica that never finished building. It is
      not a usable copy.
    - **When FAILED is older than the volume's newest backup**, the backup holds newer data than
      the copy. Prefer the backup, and keep the copy until the restore is checked.

1. Look for a copy that no Replica object names. Longhorn may have built it after the snapshot was
   taken. It lists such a directory as an Orphan:

    ```bash
    kubectl -n longhorn-system get orphans.longhorn.io -o json \
      | jq -r '.items[] | select(.spec.nodeID == "daniel-server") | [.metadata.name, (.spec.parameters | tostring)] | @tsv' \
      | grep <vol>
    ```

    A match is a copy to keep, so delete neither the Orphan nor the volume. Deleting an Orphan
    deletes its directory. Longhorn documents how to
    [export a volume from one replica directory](https://longhorn.io/docs/1.13.1/advanced-resources/data-recovery/export-from-replica/).

1. Confirm the answer on the disk (**operator-only**, on daniel-server). A usable copy has a
   directory named as DIR shows, with a `volume-head-*.img` file in it. No directory for the
   volume means that daniel-server holds no copy:

    ```bash
    sudo ls -l /var/lib/longhorn/replicas/ | grep <vol>
    ```

**Only when daniel-server is Ready and these steps find no usable copy** may you delete the volume
and restore its backup, by
[Restoring a volume under its own name](#restoring-a-volume-under-its-own-name).

To list the claims whose volume has no backup, run this read. Many of them can be rebuilt, by
*What is and isn't in the backupstore*. For the others, the copy on daniel-server is the only one:

```bash
kubectl -n longhorn-system get volumes.longhorn.io -o json \
  | jq -r '.items[] | select((.status.lastBackupAt // "") == "") | .status.kubernetesStatus.pvcName' | sort
```

## Restoring one claim on a healthy cluster

The likeliest restore is one app that lost or corrupted its data while the rest of the cluster is
fine. Take the first of these that fits:

1. **The servers hold a copy from before the damage.** Follow
    [Going back to a copy on the server](#going-back-to-a-copy-on-the-server). It downloads nothing,
    and the copy is often newer than the backup. It puts the app's whole volume back.
1. **There is no such copy, or only some files are damaged.** Follow
    [Copying data back from a backup](#copying-data-back-from-a-backup). It copies one file or
    everything, and the app keeps its volume.
1. **The volume itself is dead.** It stays `faulted`, or its file system does not mount. Follow
    [Restoring a volume under its own name](#restoring-a-volume-under-its-own-name).

**Every step that writes is operator-only.** It needs the k3s admin kubeconfig, so each command
runs as `sudo k3s kubectl`. The read-only steps use plain `kubectl` and are safe for anyone.

**What has been run.** `volume_revert.py` reverted `speedtest-config` on 2026-11-08, with the
suspend and the resume around it (`docs/recovery/drills/volume-snapshot-drills.md`, *Drill record*).
The daily restore drill (*Assurance gap* below) restores a backup into a throwaway volume, and the
Volume spec here is the drill's
(`k8s/roles/longhorn-restore-drill/templates/longhorn-restore-drill.sh.j2`). Nobody has copied data
back into a live claim, or restored a volume under its own name.

### Stopping the app, and starting it again

The procedures below use these steps. Flux must not touch the app while its data changes, so the
suspend comes before the scale-down.

**To stop the app:**

1. Hold promotions. A hand suspend is not in `digests.json`, so a promotion whose changed set
    holds the suspended tag would wait on it in `verify` until it timed out. Note the reason you
    set:

    ```bash
    gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server
    ```

1. Suspend every Flux Kustomization of the app's tag. List them with
    `kubectl -n flux-system get kustomizations | grep <tag>`: a tag can have `<tag>`,
    `<tag>-deferred`, `<tag>-snapshot` and `<tag>-verify`. Suspend each with the hand-suspend
    command in [*Stopping one service*](../deploy/flux-deploy-plane.md#stopping-one-service-flux_suspend),
    which names the `homelab-operator` field manager. `FluxSuspended` fires after 24 hours, so
    resume the same day.
1. Scale the app to zero, and wait until its pods are gone. For a StatefulSet, scale
    `statefulset/<app>`:

    ```bash
    sudo k3s kubectl -n homelab scale deployment/<app> --replicas=0
    kubectl -n homelab get pods | grep <app>
    ```

**To start the app again:**

1. Read the hold with `gh variable get DEPLOY_HOLD -R DanielH2018/server`, and compare it with the
    reason you set. The hold does not stop a `promote` run that was already past `decide`. A
    different value means such a run's `verify` failed and wrote its revision over the reason, and
    it may have reset `prod` to `last-good`. In that case, follow break-glass's *Before you clear
    `DEPLOY_HOLD` or resume a suspended tag* before you go on.
1. Resume each Kustomization with the same command and `false`. Flux applies the app at its
    rendered replica count. Wait until each Kustomization reads Ready.
1. Clear the hold:

    ```bash
    gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
    ```

1. Check the app with `uv run python scripts/diagnostics/probe.py health <tag>`, and check the data
    in the app itself.

### Going back to a copy on the server

Before each change to an app, its `<tag>-snapshot` Job takes a Longhorn snapshot inside the app's own
volume and keeps three
([Which roles opt in](drills/volume-snapshot-drills.md#which-roles-opt-in) lists the apps). The
snapshots share the volume's disks, so they help with bad data and not with a dead volume. You lose
what the app wrote after the snapshot you pick.

1. List the app's snapshots, with the time and the app version of each. No line means that the app
    keeps none, so take the next procedure:

    ```bash
    kubectl -n longhorn-system get snapshots.longhorn.io --sort-by=.metadata.creationTimestamp \
      -o custom-columns='NAME:.metadata.name,TAKEN:.metadata.creationTimestamp,IMAGE:.metadata.annotations.homelab/app-image' \
      | grep '^autodeploy-<tag>-'
    ```

    Pick the newest one from **before** the damage. Its name is
    `autodeploy-<tag>-<digest8>-<claim>-<time>`, and the next steps need the `<digest8>`. When it
    shows an older app version, the app migrates the data forward again as it starts.

1. Name the claim's volume. In the Longhorn UI, take a snapshot of that volume as it is, damage
    included, so that you can undo this procedure:

    ```bash
    kubectl -n homelab get pvc <pvc> -o jsonpath='{.spec.volumeName}{"\n"}'
    ```

1. Stop the app, by *Stopping the app, and starting it again*.
1. Do a dry run on daniel-box, from the repo root. It must name the snapshot you picked:

    ```bash
    uv run python scripts/backup/volume_revert.py --service <tag> --sha <digest8> --claim <pvc>
    ```

1. Revert the volume:

    ```bash
    sudo .venv/bin/python -B scripts/backup/volume_revert.py --service <tag> --sha <digest8> --claim <pvc> --apply
    ```

    If it stops partway, `docs/recovery/drills/volume-revert-drill-and-sizing.md` has the hand
    recovery.

1. Start the app again. Once its data is right, delete the snapshot you took by hand in the Longhorn
    UI, because no job prunes it.

### Find the volume and the backup

Every step is read-only. The examples use `homelab/<pvc>`.

1. Name the claim's volume. A dynamically provisioned claim's PV and its Longhorn volume share one
    name, `pvc-<uid>`:

    ```bash
    kubectl -n homelab get pvc <pvc> -o jsonpath='{.spec.volumeName}{"\n"}'
    ```

1. Read the volume's size, block size and backup target. The restore copies all three:

    ```bash
    kubectl -n longhorn-system get volumes.longhorn.io <vol> \
      -o jsonpath='{.spec.size} {.spec.backupBlockSize} {.spec.backupTargetName}{"\n"}'
    ```

    A blank block size means 16 MiB (`16777216`). A blank target means `default`, the B2
    target.

1. List the volume's completed backups, oldest first, and pick the newest one taken **before**
    the damage. Pick it by its time, never as "the newest": a backup taken after the damage
    holds the damage:

    ```bash
    kubectl -n longhorn-system get backups.longhorn.io -o json \
      | jq -r --arg vol <vol> '.items[]
          | select(.status.volumeName == $vol and .status.state == "Completed")
          | [.status.snapshotCreatedAt, .metadata.name] | @tsv' | sort
    ```

    The weekly tier keeps few backups (the *Retain* column above), so the one you need may be off
    the list. [A weekly backup deleted under 7 days ago](#a-weekly-backup-deleted-under-7-days-ago)
    can come back.

    Polling of the backupstore is off (step 3 of the total-loss procedure). A backup that
    Longhorn took itself has a Backup CR. If the list lacks one you expect, choose *Sync Backup
    Volume* in that volume's menu on the Longhorn UI's Backup page.

1. Read the target's URL, because the restored volume's `fromBackup` starts with it:

    ```bash
    kubectl -n longhorn-system get backuptargets.longhorn.io <target> \
      -o jsonpath='{.spec.backupTargetURL}{"\n"}'
    ```

    A blank URL means the target is disarmed. Re-arm it before you restore.

### A weekly backup deleted under 7 days ago

**Nobody has run these steps on this bucket.** Longhorn's delete only hides a file in B2, and the
bucket keeps a hidden file for 7 days. So a weekly backup that `retain` deleted less than 7 days ago
can come back. This does not work for the daily volumes, because R2 keeps no deleted file. A
snapshot on the servers is quicker when one is old enough
([Going back to a copy on the server](#going-back-to-a-copy-on-the-server)).

Every step is **operator-only** and needs the B2 account's master key. Finish the restore before the
volume's next weekly run, which deletes the same backup again.

1. List the hidden names by step 4 of
    [A backup store was deleted or emptied](break-glass.md#scenario-a-backup-store-was-deleted-or-emptied).
    Then keep this volume's names. The second list names the deleted backup's own `.cfg` file:

    ```bash
    grep '/<vol>/blocks/' hidden.txt > blocks.txt
    grep '/<vol>/backups/' hidden.txt > backups.txt
    wc -l blocks.txt backups.txt
    ```

1. Bring the blocks back first and the backup's file last, so that Longhorn never lists a backup
    whose blocks are missing. Each name costs one Class C call, against 2,500 a day:

    ```bash
    cat blocks.txt backups.txt | while read -r name; do
      b2 file unhide "b2://daniel-server-kopia/$name" </dev/null
    done
    ```

1. In the Longhorn UI, choose *Sync Backup Volume* in the volume's menu on the Backup page. The
    backup is on the list again. If a block is still missing, the restore fails and nothing more
    is lost.

### Copying data back from a backup

This procedure restores the backup into a second volume beside the app, as the daily drill does, and
copies out one file or everything. The app keeps its claim, its volume and its backup history, and it
runs until you copy data back. Every step that writes is operator-only.

1. Run *Find the volume and the backup* to name the backup.
1. Restore it into a throwaway volume with a PV and a claim. The volume carries the `no-backup`
    label, so no RecurringJob backs it up. A volume made in Longhorn's own pages has no such label,
    and the daily job would back it up. Keep `numberOfReplicas` at 1, because Longhorn downloads the
    backup once for each replica and B2 caps a day's downloads. Never name it
    `restore-drill-<pvc>`, because the daily drill deletes every object with that prefix:

    ```yaml
    apiVersion: longhorn.io/v1beta2
    kind: Volume
    metadata:
      name: recover-file-<pvc>
      namespace: longhorn-system
      labels:
        recurring-job-group.longhorn.io/no-backup: enabled
    spec:
      frontend: blockdev
      backupTargetName: <target>
      backupBlockSize: "<block size>"
      fromBackup: "<target URL>?backup=<backup>&volume=<vol>"
      numberOfReplicas: 1
      size: "<size>"
    ---
    apiVersion: v1
    kind: PersistentVolume
    metadata:
      name: recover-file-<pvc>
    spec:
      capacity:
        storage: <size>
      accessModes: ["ReadWriteOnce"]
      persistentVolumeReclaimPolicy: Retain
      storageClassName: longhorn-static
      csi:
        driver: driver.longhorn.io
        volumeHandle: recover-file-<pvc>
        fsType: ext4
    ---
    apiVersion: v1
    kind: PersistentVolumeClaim
    metadata:
      name: recover-file-<pvc>
      namespace: homelab
    spec:
      accessModes: ["ReadWriteOnce"]
      storageClassName: longhorn-static
      volumeName: recover-file-<pvc>
      resources:
        requests:
          storage: <size>
    ```

    Apply it with `sudo k3s kubectl apply -f`, then repeat this read until it prints
    `detached false`:

    ```bash
    kubectl -n longhorn-system get volumes.longhorn.io recover-file-<pvc> \
      -o jsonpath='{.status.state} {.status.restoreRequired}{"\n"}'
    ```

1. Mount the restored claim read-only in a pod that holds a shell and `tar`, which
    `kubectl cp` needs:

    ```yaml
    apiVersion: v1
    kind: Pod
    metadata:
      name: recover-file-<pvc>
      namespace: homelab
    spec:
      containers:
        - name: shell
          image: busybox
          command: ["sleep", "3600"]
          volumeMounts:
            - {name: restored, mountPath: /restored, readOnly: true}
      volumes:
        - name: restored
          persistentVolumeClaim: {claimName: recover-file-<pvc>, readOnly: true}
    ```

1. Look at the restored data, and copy a file out to read or keep it. This step leaves the live
    claim alone:

    ```bash
    sudo k3s kubectl -n homelab cp recover-file-<pvc>:/restored/<path> ./<file>
    ```

1. To put data back into the live claim, first take a snapshot of the live volume in the Longhorn
    UI, so that the damaged state survives. Until you delete that snapshot, the volume can use up to
    twice its space.
1. Stop the app, by *Stopping the app, and starting it again*. A running app can overwrite
    the restored file with its own copy, as it does a SQLite database it holds open. Its pod
    also holds the claim's volume attached on its own node.
1. Delete the pod and re-create it with the live claim mounted read-write as well:

    ```yaml
          volumeMounts:
            - {name: restored, mountPath: /restored, readOnly: true}
            - {name: live, mountPath: /live}
      volumes:
        - name: restored
          persistentVolumeClaim: {claimName: recover-file-<pvc>, readOnly: true}
        - name: live
          persistentVolumeClaim: {claimName: <pvc>}
    ```

    Copy inside the pod with `cp -a`, which keeps each file's owner and mode. **For one file:**

    ```bash
    sudo k3s kubectl -n homelab exec recover-file-<pvc> -- cp -a /restored/<path> /live/<path>
    ```

    For a SQLite database, also delete the live `<path>-wal` and `<path>-shm` files, and copy the
    restored ones when they exist. An old side file beside a restored database corrupts it.

    **For everything**, empty the live volume first, so that no newer file stays beside the older
    data:

    ```bash
    sudo k3s kubectl -n homelab exec recover-file-<pvc> -- \
      sh -c 'find /live -mindepth 1 -delete && cp -a /restored/. /live/'
    ```

1. Delete the pod, the claim, the PV and the volume. The PV's `Retain` policy keeps the volume
    after the claim goes, so delete each:

    ```bash
    sudo k3s kubectl -n homelab delete pod recover-file-<pvc>
    sudo k3s kubectl -n homelab delete pvc recover-file-<pvc>
    sudo k3s kubectl delete pv recover-file-<pvc>
    sudo k3s kubectl -n longhorn-system delete volumes.longhorn.io recover-file-<pvc>
    ```

1. If you stopped the app, start it again. Once its data is right, delete the snapshot you took by
    hand in the Longhorn UI, because no job prunes it.

### Restoring a volume under its own name

Use this for a volume that is dead, after
[Does daniel-server hold a usable copy?](#does-daniel-server-hold-a-usable-copy) finds no copy to
keep. It is also the way back when a restored etcd snapshot names a volume whose data is gone. The
restore needs the old volume deleted first, and **that delete also removes the app's PV and claim**
(`controller/volume_controller.go` in longhorn-manager v1.13.1). While Flux runs, it creates the
claim again, the `longhorn` class provisions an empty volume for it, and the app starts with no data.
So Flux and the app stop first. Every step is **operator-only**, and nobody has run this order.

1. Write down the claim's name, its volume's name and the backup, by *Find the volume and the
    backup*. The claim is gone after step 4.
1. Stop Flux from creating the claim again.
    - **For one app**, follow *To stop the app* above.
    - **For many volumes**, hold promotions the same way, then stop the controller that applies every
      app. Nothing scales it back:

        ```bash
        sudo k3s kubectl -n flux-system scale deployment/kustomize-controller --replicas=0
        ```

1. Scale each app that uses a dead volume to zero, and wait until its pods are gone. `Used By` in
    the first command's output names the pods. A pod that still exists keeps the old claim, and the
    old claim can take the restored volume with it when it goes:

    ```bash
    kubectl -n homelab describe pvc <pvc>
    sudo k3s kubectl -n homelab scale deployment/<app> --replicas=0
    kubectl -n homelab get pods | grep <app>
    ```

1. Delete the dead volume in the Longhorn UI. Then check that its claim and its PV are gone. Both
    commands must answer `NotFound` before you go on:

    ```bash
    kubectl -n homelab get pvc <pvc>
    kubectl get pv <vol>
    ```

1. After an etcd restore, force a sync of both targets by step 3 of
    [the total-loss procedure](#procedure-fresh-host-total-loss), because the snapshot can list a
    backup that was deleted since.
1. On the Longhorn UI's Backup page, restore the backup under the volume's original name, with the
    replica count set to 1. When a server has a new disk, Longhorn puts nothing on that disk until
    step 7 of
    [daniel-box is dead, daniel-server survives](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives).
1. Once the volume is restored, select it on the *Volume* page and choose *Create PV/PVC* with *Use
    Previous PVC*. Type `longhorn` into the StorageClassName field. Step 4 of
    [the total-loss procedure](#procedure-fresh-host-total-loss) says why, and how to read both
    classes back.
1. Check that the claim is bound to the restored volume. It must print `Bound` and the volume's
    name:

    ```bash
    kubectl -n homelab get pvc <pvc> -o jsonpath='{.status.phase} {.spec.volumeName}{"\n"}'
    ```

1. Start Flux again. For one app, follow *To start the app again*. For many volumes, start the
    controller, wait until the Kustomizations read Ready, then clear the hold:

    ```bash
    sudo k3s kubectl -n flux-system scale deployment/kustomize-controller --replicas=1
    kubectl -n flux-system get kustomizations
    ```

1. Once the volume is attached to its running app, set its replica count to 2 in the Longhorn UI
    (*Update Replicas Count*). Until the volume reads `healthy`, its data is on one server only.

## After a whole-cluster cold start (both nodes down at once)

A whole-cluster cold start fails every replica of every attached volume, and Longhorn
auto-salvages them. Accepted: auto-salvage is the designed recovery, and on 2026-10-08 every
salvaged volume returned to `healthy`.
The hazard that follows is a weekly shard's missed run, which the `longhorn-seed` CronJob repeats.

**The 2026-10-08 measurement.** Both nodes rebooted on 2026-10-05: daniel-box at 23:55:01,
daniel-server at 23:59:26. The k3s API stayed down for about 70 h. The reboot killed
every instance-manager process. Instance-manager pods run with `restartPolicy: Never`, and nothing
could restart them while the API was down. When the API returned at 21:55, longhorn-manager found
both pods `in phase Failed` and recreated them. It then marked every engine and replica those
pods had hosted as ERROR (`shouldn't contain the running instance`). Loki shows 39 volumes
auto-salvaged between 21:56:24 and 21:56:29. The 21:55:24 failures in Loki record when Longhorn
noticed the loss, not when the replicas stopped. Loki ran in the cluster too, so it holds no
lines from inside the outage.

**Why a weekly volume can miss its run.** The CronJob controller fires each missed RecurringJob
once on recovery. On 2026-10-08 it created the d2, d3 and d4 Jobs at 21:55:20. Each Job filtered
its volumes at 21:55:26. Any volume already marked `faulted` was skipped
(`Cannot create job for <vol> volume in state attached`). Volumes not yet marked were backed up
normally, even while being salvaged. Longhorn does not retry a skipped volume, and the Job still
reports `succeeded=1`. Three weekly volumes were skipped: prowlarr-config (d4), valheim-config
(d2) and karakeep-data (d3). A volume in the daily tier recovers on the next night's run.

**Nothing needs doing by hand.** The `longhorn-seed` CronJob backs up each weekly volume whose
newest backup is older than 174 h, or that has none, one an hour and four a day
(`k8s/roles/longhorn-seed/CLAUDE.md`). A skipped volume is therefore backed up about six hours
after the run it missed. While a backup to the same target ended in Error that UTC day, the job
waits for the next day. To see what it seeds and what it holds back, and why:

```bash
uv run python scripts/diagnostics/probe.py loki-query --since 24h '{container="longhorn-seed"}'
```

`LonghornBackupHealthFailed` still names a weekly volume the job could not back up, once its
newest backup passes `k3s_longhorn_weekly_backup_max_age_hours` (198 h).

To back up a volume before the job does, use *Create Backup* on the volume in the Longhorn UI.
No RecurringJob prunes that backup: `scripts/backup/longhorn_reap.py backups --mode hand-made`
does.

## A stale iSCSI session blocks an attach

**The symptom.** A pod loops in `ContainerCreating`, and Longhorn deletes it about
every 30 s through `auto-delete-pod-when-volume-detached-unexpectedly`. The pod churn hides the
cause. The instance-manager on the attaching node logs the decisive line:

```text
Failed to init frontend ... failed to logout target ... iscsiadm: initiator reported error (32 - target likely not connected)
```

**The cause.** A replaced instance-manager leaves the iSCSI sessions it served in the node's
kernel. Each one stays in state `FREE` with a `failed` connection. The next time its volume
attaches on that node, the engine's frontend init tries to log the old session out, gets
error 32, and exits. On 2026-10-21 the instance-manager that daniel-server replaced at
2026-10-18T17:48:11Z had left sessions 2 and 14 behind. They blocked Alertmanager's and
Grafana's volumes when Flux took over observability.

**How it surfaces.** The node-exporter DaemonSet's `iscsi-sessions` sidecar writes one
`homelab_iscsi_session_info` series per session on each k3s node, read from
`/sys/class/iscsi_session/*/state`. `IscsiSessionStale` fires for a session that has not been
`LOGGED_IN` for 15 minutes, and its labels name the node, the session and the target. A
stale session alerts before anything tries to attach its volume. The rule is in
`k8s/roles/observability/files/rules/host-checks.yaml`.

**The cleanup.** The operator runs these steps over SSH on the node the alert names. They
need root. The sequence uses the standard open-iscsi commands, and it was not yet run against
a live stale session when this section was written. `<sid>` is the number in the alert's
`session` label (`session2` gives `2`), and `<iqn>` is its `target` label.

1. Confirm that the session's volume is not attached on this node. The volume name is the
   part of `<iqn>` after `io.longhorn:`. A volume that is detached, or attached to the other
   node, is safe to clean up:

    ```bash
    kubectl -n longhorn-system get volumes.longhorn.io <pvc-…> \
      -o jsonpath='{.status.state} {.status.currentNodeID}{"\n"}'
    ```

    If the volume is attached on this node, scale its workload to 0 first. To wait for the
    volume to detach, run:

    ```bash
    cc-wait k8s-field -n longhorn-system volumes.longhorn.io/<pvc-…> \
      '{.status.state}' --equals detached
    ```

2. List the SCSI disks behind the session, then delete each one so that no block device
   still points at the dead session:

    ```bash
    sudo iscsiadm -m session -r <sid> -P 3 | grep 'Attached scsi disk'
    echo 1 | sudo tee /sys/block/<sdX>/device/delete
    ```

3. Log out of this one session, then delete the target's node record so that `iscsid` never
   logs back in to it. `-r <sid>` limits the logout to this session, where a logout by
   target would also end a live session to the same target:

    ```bash
    sudo iscsiadm -m session -r <sid> -u
    sudo iscsiadm -m node -T <iqn> -o delete
    ```

    The logout can fail with the same error 32 the engine hit. Run the `-o delete` anyway,
    then go on to step 4.

4. Check that `/sys/class/iscsi_session/session<sid>` is gone. The alert clears within a
   minute or two, after the sidecar writes again and Prometheus scrapes the file.

If the session survives these steps, drain the node and reboot it. A reboot clears every
kernel session.

## Assurance gap (known, narrowing)

Backups are verified to *complete* (the backup-plane heartbeat) and to *restore*, two volumes
a day, rotating over the whole backup set. What the tiers do not give you is
simultaneity. See the daily drill below for what the fleet-wide claim actually is.

The first restore drill (2026-08-15, `traefik-acme`) failed on a B2 Class-B cap, not on the
data, and the cap surfaced as `cannot find volume.cfg in backupstore` (step 3). The retry on
2026-08-16 passed. A restore `Volume` CR needs `spec.backupTargetName`, or it resolves
against the volume's default target.

**Scheduled since 2026-08-19; daily and rotating since 2026-08-20.**
The CronJob `longhorn-restore-drill` in `homelab` (`k8s/roles/longhorn-restore-drill/`,
script `longhorn-restore-drill.sh.j2`) is scheduled for 12:10 and 14:10 UTC every day, after
that day's backup jobs. Each run restores the
newest backup of ONE volume into a throwaway volume,
checks the restored filesystem has files and clears a byte floor, then tears everything down. It
resolves the backup, volume and size from the cluster — the hand-run version pinned all three, and
a pinned backup ID dies the day retention deletes it.

**Which volume rotates.** Candidates are every volume carrying a
`recurring-job-group.longhorn.io/*` label other than `no-backup` — the same selector check 4 uses,
and the only one that cannot drift from what the RecurringJobs really select. Each run drills
the least-recently-*attempted* candidate that the day's B2 budget allows, so a full cycle takes
about one day per two candidates.
The drill writes the candidates to the `candidates` key of the ConfigMap
`longhorn-restore-drill-stamps`, one per line, so half that key's line count is the cycle length
in days. Ordering by attempt rather than by success
is deliberate: a volume that fails every drill would otherwise stay the least-recently succeeded
forever, be picked every run, and starve every other candidate.

A candidate with no Completed backup is skipped rather than failed — check 4 already pages
per-volume for that, and failing here would burn a rotation slot re-reporting it.

The rotation covers **both targets**. The drill was pinned to a B2 volume until 2026-08-20,
because B2 is the store under a transaction cap and drilling an R2 volume proves Cloudflare
instead. That still holds for each run, and stops mattering once every volume comes up in turn: each
target is proven on the days its own volumes are drilled. R2 restores are free (10M Class B per
month, zero egress), and the 16 MiB block change of 2026-08-19 cut B2's per-restore cost eightfold
— a whole cycle now costs less than one day's measured baseline Class B spend.

**B2's daily download cap does bound the drill.** On 2026-12-27 two B2 restores before 04:30 UTC
spent it, and that day's weekly backup failed. A drill therefore runs only after the day's backup
jobs, and `k3s_longhorn_restore_drill_b2_daily_budget_bytes` limits what one UTC day restores from
B2 (`k8s/roles/longhorn-restore-drill/docs/longhorn-restore-drill-record.md`, *The drill never spends the B2 download
cap a weekly backup needs*).

**Checks 7, 8 and 13 of the backup heartbeat watch it**, and they answer different questions. Check 7
is liveness: the drill writes the ConfigMap's `last-success` key only after its data
assertions pass, and check 7 pages when that stamp is missing, unparseable, or older than
`k3s_longhorn_restore_drill_max_age_days` (3 — two tolerated bad days). It fails closed: a drill
that has never run is reported, not skipped.

Check 8 is coverage, and rotation is what made it necessary — a green check 7 now means one
candidate volume restored. It reads the candidate list the drill publishes to the
`candidates` key and pages, by name, for any candidate whose
`success.<pvc>` key is missing or older than one full cycle plus
`k3s_longhorn_restore_drill_coverage_slack_days`. The grace is measured **per volume**, from the
`seen.<pvc>` key the drill writes the first time that volume appears as a candidate — so a
fresh deploy does not page for volumes whose turn has not come, and neither does a volume that
joins the backup set later. A rotation-wide start date would flag every such volume the day it
joined.

Check 13 names a volume that failed its drill and the one retry. `LonghornRestoreTestFailed`
pages it as a critical alert of its own, one per volume, about an hour after the failed retry
starts. *A volume failed its restore test twice* below has the steps.

The candidate list is written after the drill's `actualSize` cap
(`k3s_longhorn_restore_drill_max_actual_bytes`), so a volume that grows past the cap would leave
the rotation and check 8 together. The drill therefore also writes
the `excluded_oversize` key, one `<pvc>\t<actualSize>` line per backed-up
volume the cap keeps out, and the heartbeat pages naming each one. The page clears on the next
drill run after the cap is raised, the volume's snapshots are pruned and trimmed, or the volume
moves to `no-backup`.

The drill also restores into a PVC in the source volume's namespace, so it skips a backed-up
volume whose `status.kubernetesStatus.pvcName` is empty, such as a released PVC whose volume is
still in a backup group. It writes each one to the `excluded_nopvc` key,
one volume name per line, and the heartbeat pages naming it. A volume that is both over the cap
and unbound is listed only in `excluded_oversize`. The page clears on the next drill run after a
PVC is bound to the volume again, the volume is deleted, or it moves to `no-backup`.

**The drill's stamps live in a ConfigMap.** The drill, checks 7, 8 and 13, gate 2 of
`docs/recovery/upgrades/longhorn-upgrade.md` and the drill's row of `docs/reference/state.md` each use the
ConfigMap `longhorn-restore-drill-stamps` in `k8s_namespace` (`homelab`).
The drill reads it once per run with `get` and writes each stamp with a merge `patch`. A missing
key is epoch 0. A failed patch fails the run, so a run that cannot stamp restores nothing, and a
ConfigMap that does not exist fails the run with `stamp ConfigMap absent`. The keys:

| ConfigMap key | Value |
|---|---|
| `last-success` | the epoch of the last passing drill |
| `candidates` | one PVC per line |
| `excluded_oversize` | one `<volume><TAB><actualSize>` per line |
| `excluded_nopvc` | one volume per line |
| `seen.<pvc>` | the epoch the drill first saw the candidate |
| `success.<pvc>` | the epoch of the candidate's last passing drill |
| `sqlite.<pvc>`, `postgres.<pvc>` | `<epoch> checked=<n>`, the databases of each kind on the last passing drill; only the drill reads these |
| `attempts.<pvc>`, `retries.<pvc>` | the epoch of the last attempt and retry; only the drill reads these |
| `failing.<pvc>` | the epoch of the first retry since the candidate's last pass, which check 13 compares with `success.<pvc>` |

An absent ConfigMap, or one with no `last-success`, is a drill that has never passed: check 7
pages, the upgrade gate fails gate 2, and the state page shows the row as never run. No reader
falls back to a host directory. A failed
ConfigMap read is its own fault: the heartbeat reports it as a failed fetch, the upgrade gate
exits 69, and the state page marks the row unreadable. A candidate with no `seen.<pvc>` key
takes the ConfigMap's `creationTimestamp` as its seen time, so check 8 flags it once the
coverage window passes instead of skipping it. Check 8 also pages at once when the candidate
list is non-empty and no candidate has a seen entry, because that means the drill's state did
not persist.

What is still not covered: each day proves two volumes, so at any moment the fleet-wide claim is
"every volume restored within the last cycle," not "every volume restores right now." A full
restore from B2 also takes days, because B2 caps a day's downloads (step 4 of the total-loss
procedure). Lean on the 7-day hidden-version window (`daysFromHidingToDeleting: 7` on the bucket)
if something looks wrong mid-restore.

A pass proves less for a volume with no SQLite or Postgres database, such as `livesync-data`,
`zigbee2mqtt-data` or `valheim-config`. The drill checks only that such a volume holds files. No
drill starts an app on restored data.

### A volume failed its restore test twice

`LonghornRestoreTestFailed` names the volume. It also says how many days the last good copy is
kept: the newest backup that passed a test, until its job's `retain` deletes it. The copies made
since then are untested, and the newest of them failed.

The alert stays until that volume passes a test. Another volume's pass does not clear it, and
neither does a third failure. A volume that leaves the drill's candidates clears it too, and the
oversize, no-PVC and tier checks report that volume.

1. Read the reason: `uv run python scripts/diagnostics/probe.py loki-query --since 3d
   '{container="longhorn-restore-drill"} |= "FAIL"'`.
2. If the backup store refused the read, the data may be good. The drill
   writes `NOT TESTED` in its `FAIL:` line then. An error that names an exceeded cap does not raise
   this alert. A missing `volume.cfg` does, because a spent cap and a lost file read the same: check
   the console's *Caps & Alerts* page. Fix the store first, then go to step 4.
3. If the restored data is bad, find out whether the live volume is bad too. If the live volume is
   good, take a backup of it with `backupMode: full`, which is **operator-only**. An ordinary
   backup skips every block the store already holds, the damaged one included. If the live volume
   is bad, restore the last good copy before its job deletes it
   ([Restoring one claim on a healthy cluster](#restoring-one-claim-on-a-healthy-cluster)). When no
   tested copy is listed any more, look for a snapshot on the servers first, then for
   [a weekly backup deleted under 7 days ago](#a-weekly-backup-deleted-under-7-days-ago).
4. Test the volume again without waiting for its turn. The pinned Job is **operator-only**, and
   `docs/hosts/k3s-node-plane-crons-and-incidents.md` has its command. A pass clears the alert
   within about 40 minutes.
