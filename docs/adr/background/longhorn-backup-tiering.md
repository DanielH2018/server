# Longhorn Backup Tiers

Longhorn backs up volumes to two places. A short list of volumes goes to Cloudflare R2 every day.
Every other backed-up volume goes to Backblaze B2 once a week, one seventh of them each day. A
volume on the `longhorn-nobackup` StorageClass has no backup at all. The weekly tier exists because
B2's free tier caps both daily transactions and stored bytes.

`k8s/roles/longhorn-backup/CLAUDE.md` holds the rules for editing the schedules.

## Tier map

| Tier | Target | Runs (UTC) | Keeps | Worst-case restore |
|---|---|---|---|---|
| Daily | R2 (`r2`) | 03:30 | 21 backups | a day old |
| Weekly | B2 (`default`) | 04:30, on the volume's weekday | 2 backups, about a fortnight | a week old |
| None | | | | |

A trim runs at 06:10 UTC, after both backup windows. The daily lock sweep runs at 07:30 UTC.

A volume's `spec.backupTargetName` says which store its backups land in. Restoring an R2 volume
means selecting the `r2` target, not `default`
([Longhorn disaster recovery](../../recovery/longhorn-disaster-recovery.md)). R2 holds the TLS
material, the SSO store, the password vault, the two home-automation stores, n8n's workflow export
and the Airflow warehouse, so they survive a failure of the whole B2 account: a cap, a billing
fault or a revoked key. The warehouse holds
daily history that its sources discard within a week
([Daily Backups to R2, Weekly to B2](../0007-backup-tiering-r2-daily-b2-weekly.md)).

Each service's entry in `k8s/services.yml` declares its claims' tiers. `weekly_backup_claims` gives
a claim its weekday, with 0 for Sunday, so moving load between weekdays moves only the claims you
name. `r2_backup_claims` and `no_backup_claims` do the same for the other two tiers.

--8<-- "assets/generated/fragments/longhorn-volume-shards.md"

The table lists the volumes the three tier lists name. Every other volume sits on
`longhorn-nobackup`. The [services page](../../reference/services.md) carries the backup tier of
each service.

`k3s_longhorn_backup_armed` and `k3s_longhorn_r2_armed` in
`k8s/roles/longhorn-backup/defaults/main.yml` arm and disarm the two targets. A disarmed target has
a blank URL. Blank the B2 target to stop a transaction-cap retry loop.

### What each volume leaves out, and why

Longhorn backs up whole block volumes and cannot exclude a path. Unchanged blocks are never
uploaded again, so static junk costs little after the first backup. Churn is what costs: logs,
caches and rewritten zips. So a high-churn path goes to an emptyDir or to a second claim, and a
volume that holds only unwanted data goes to `no-backup`.

- `home-assistant-config` (daily): `.cache/` is an emptyDir. `hacs_frontend/` stays, because it is
  static.
- `zigbee2mqtt-data` (daily): `log/` is an emptyDir.
- `n8n-data`, `n8n-files`: `.cache/` is an emptyDir. The database's write-ahead log (WAL) churn is
  accepted.
- `karakeep-data`: Karakeep takes no screenshots
  (`CRAWLER_STORE_SCREENSHOT=false`), because screenshots cannot be split from the other assets by
  path. With screenshots on, new and pruned assets uploaded 0.28 to 0.36 GB a week.
- `freshrss-config`: `data/cache/` is an emptyDir.
- `authelia-config` (daily): the logs are an emptyDir.
- `wg-easy-config`: everything stays. It holds the peer keys.
- `traefik-acme` (daily): it holds only the ACME state.
- `code-server-workspace`: the workspace, `.ssh`, `.config` and the git identity, about 2.5 MB.
- `code-server-config` (no backup): extensions and caches. The image reinstalls all seven
  extensions on every container start. Backed up, this volume was 52% of a 13.72 GiB set, and
  restoring it took 147% of B2's daily download-request allowance.
- `jellyfin-config`: `transcodes/` is an emptyDir, and `metadata/People/` is on `media-data`.
  Metadata, attachments and subtitles stay, because fetching a whole library's metadata again
  hammers the providers. The claim uploads 0.74 to 0.84 GB a week from scattered database writes.
  The operator keeps it on backup so users, watch history and plugin settings survive a lost
  volume (2026-12-24).
- `sonarr-config`, `radarr-config`, `prowlarr-config`, `qbittorrent-config`: MediaCover, logs and
  Definitions stay, because the weekly schedule bounds them.
- `lidarr-config` (no backup): Lidarr's daily Housekeeping runs `VACUUM` on `lidarr.db`, which
  uploaded 0.71 to 0.89 GB a week, and Lidarr has no setting to stop it. B2 stores Lidarr's own
  weekly zip instead: the `lidarr-backups` claim at `/config/Backups`, about 45 MB a week.
  `MediaCover/` is on `media-data`.
- `valheim-config`: the world saves. The image's hourly world zips go to the no-backup
  `valheim-server` claim (`BACKUPS_DIRECTORY`).
- `valheim-stats-data`: a small statistics database.
- `navidrome-data`: Navidrome's SQLite database, not the music library. Nothing backs up the
  library. The artwork and converted-audio caches are an emptyDir (`ND_CACHEFOLDER`), after they
  put 0.41 GB into one weekly backup.
- `livesync-data`: the CouchDB store behind Obsidian LiveSync. LiveSync's end-to-end encryption
  leaves only ciphertext in it, so its B2 copy is the one off-site copy of the vault that leaks
  nothing. The `vault-mcp` claims hold the decrypted copy and have no backup.
- `crowdsec-db` (no backup).

A Longhorn snapshot is crash-consistent, so a restored SQLite database is as good as its last
checkpoint or better. For LiveSync, the source of truth is the markdown on each Obsidian client,
and "Rebuild everything" uploads the database again from a device.

## What a backup costs

B2's free tier caps two things separately: transactions per day and 10 GB of stored bytes. A change
that fixes one can leave the other untouched. Backblaze's *Caps & Alerts* page is the only measure
of transaction spend, so read it after you add a volume or change a weekday. Nothing in this repo
measures or predicts it (operator ruling 2026-12-22).

### Transactions

**A prune costs more than an upload.** Longhorn enforces `retain` by deleting each excess backup,
and each deletion lists the volume's whole block tree. A listing is a B2 Class C transaction,
against 2,500 a day. A prune costs about 1.28 listings per stored block, whether or not the volume
changed. It runs once per deleted backup: a volume at 11 backups with `retain: 4` costs seven full
walks at once. A backlog of 93 backups once queued about 22,989 Class C transactions, nine days of
cap, before any new data moved. Drain a backlog directly against the B2 API before you arm the
target, because a delete is Class A and unmetered.

With 16 MiB blocks, the worst weekday projected on 2026-08-20 costs about 220 Class C, against 2,100 (the cap less
a 400 reserve).

Nothing counts backups against the caps. B2's per-class counters are Partner-tier only, so never
publish a figure derived from logs as a fraction of a cap. `B2Unreachable` reports a cap once B2
refuses a call, and the `longhorn-seed` CronJob starts at most four backups a day.

### Which backups `retain` prunes

A RecurringJob prunes only its own backups, and only for volumes its `groups:` selects. A weekday
job therefore prunes nothing until its third run, so a new tier's prune cost starts about three
weeks late. These backups belong to no job, and only `scripts/backup/longhorn_reap.py backups`
removes them. It does a dry run by default.

| Backups no job prunes | Reaper mode |
|---|---|
| Left behind when a volume changes tier | `--mode strays` (the default), once the volume has weekly backups |
| Backups with no job label: made by hand, or seeded without one | `--mode hand-made` |
| Every backup of a deleted volume, with a job label or without one | `--mode strays` with `--apply-deleted-volumes` |

The hand-made mode waits until the volume holds `--seed-floor` (default 2) completed backups that
carry a job label. It takes `--claim`, which spends Class C one volume at a time. It keeps a backup
taken after the job rotation started, as a deliberate recovery point.
The `longhorn-seed` CronJob labels its seeds with the owning job, so the job prunes them.

A rebuilt volume leaves its old chain on a deleted volume, which `--apply-deleted-volumes`
deletes. It does not check that the new volume has a backup, so check that first. The dry run
prints `<no job label>` beside a backup somebody made by hand, so read those before you delete.

To drain by hand, list with `b2_list_file_versions`, **not** `b2_list_file_names`. Deleting one
version of an object promotes the older one, so the backup's blocks are gone but the backup stays.
A drain that reports success can leave volumes over retention. List again afterwards.

### Stored bytes

B2 bills every block that any retained backup references, plus hidden versions.

- **A rewritten file costs new blocks every week.** A less frequent schedule does not help. Hourly
  zips in `valheim-config` once uploaded about 2.2 GB a week and made the volume 5.01 GB of a
  7.59 GB bucket. Move such files to a no-backup claim.
- **Deleting files does not shrink a backup. A trim does.** A filesystem delete unmaps nothing
  underneath. Run:

```bash
findmnt -rn -o TARGET,SOURCE | grep <pvc-name>          # find the globalmount handle
sudo fstrim -v /var/lib/kubelet/plugins/kubernetes.io/csi/driver.longhorn.io/<handle>/globalmount
```

- **A trim empties a 16 MiB backup block only when nothing in it is in use.** A volume whose data is
  spread over its blocks keeps nearly all of them. On 2026-12-30 a trim had taken Karakeep's disk
  from 2.65 GB to 0.50 GB, and its next backup still held 171 blocks against 175.
- **Snapshots pin the old blocks.** Rotation does not release them, because the snapshot under a
  pruned backup stays as the base of the next one. Delete the snapshots, remount, then trim, in that
  order. Under Flux, follow the five steps below, because Flux undoes a plain scale-down. ext4 skips block groups it has trimmed since the mount. A `rollout restart` is not a
  remount, because kubelet keeps the volume staged on the same node. The remount needs the
  workload at 0 replicas until the Volume reads `detached`:

```bash
cc-wait k8s-field -n longhorn-system volumes.longhorn.io/<pvc-name> \
  '{.status.state}' --equals detached
```

On `valheim-config` this took `actualSize` from 3.61 GB to 215 MB, and the bill from 7.64 GB to
2.68 GB once the hidden versions expired.

### Releasing blocks that snapshots pin

Releasing pinned blocks takes five steps under Flux. Flux re-applies `replicas: 1` within
seconds of a plain scale-down, so the volume never detaches. The purge also folds every deleted
snapshot into the one directly under the volume head. That snapshot cannot merge into the head,
and with `remove-snapshots-during-filesystem-trim` off cluster-wide, a plain trim does not reach
it. Every step is operator-only, because each one writes to the cluster or needs root:

1. Delete the volume's snapshots. Each delete returns in seconds except the newest, whose
   finalizer waits for the purge; Ctrl-C is safe, because the delete is already recorded.

    ```bash
    sudo k3s kubectl -n longhorn-system delete snapshots.longhorn.io -l longhornvolume=<pvc-name>
    ```

1. Purge, through the longhorn-manager pod on the volume's own node. Read its address with
   `sudo k3s kubectl -n longhorn-system get pods -l app=longhorn-manager -o wide`; the call
   prints `200` when Longhorn accepts it.

    ```bash
    curl -s -X POST "http://<manager-ip>:9500/v1/volumes/<pvc-name>?action=snapshotPurge" -o /dev/null -w '%{http_code}\n'
    ```

1. Remount with the role's Kustomization suspended, and resume it straight after. A
   suspended Kustomization blocks every deploy of the role, and `FluxSuspended` fires only
   after 24 hours.

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization <tag> --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
    sudo k3s kubectl -n homelab scale deploy/<workload> --replicas=0
    cc-wait k8s-field -n longhorn-system volumes.longhorn.io/<pvc-name> '{.status.state}' --equals detached
    sudo k3s kubectl -n homelab scale deploy/<workload> --replicas=1
    sudo k3s kubectl -n flux-system patch kustomization <tag> --type merge --field-manager=homelab-operator -p '{"spec":{"suspend":false}}'
    ```

1. Once the pod is Ready, turn the trim's reach into removed snapshots on for this volume
   alone. The cluster-wide setting stays off by the operator's ruling
   (`scripts/backup/longhorn_reap_lib/snapshots.py`).

    ```bash
    sudo k3s kubectl -n longhorn-system patch volumes.longhorn.io <pvc-name> --type merge -p '{"spec":{"unmapMarkSnapChainRemoved":"enabled"}}'
    ```

1. Trim, then put the volume back on the cluster-wide setting:

    ```bash
    sudo fstrim -v /var/lib/kubelet/plugins/kubernetes.io/csi/driver.longhorn.io/<handle>/globalmount
    sudo k3s kubectl -n longhorn-system patch volumes.longhorn.io <pvc-name> --type merge -p '{"spec":{"unmapMarkSnapChainRemoved":"ignored"}}'
    ```

On `lidarr-config` the purge alone took `actualSize` from 3.09 GB to 1.69 GB. The trim then
freed 1.6 GiB and left 0.42 GB, against a 0.25 GB filesystem. Deleting the snapshots also
deletes the role's local revert points, while its B2 backups stay as they are.

### Reading the bill

The monitor-bridge `b2_storage` check sums live and hidden bytes from `b2_list_file_versions`, and
fails above 80% of 10 GB. It read 4.91 GB (49%) over 2056 versions on 2026-12-16. Reading the figure
needs no B2 key: run `probe.py loki-query --since 24h '{container="monitor-bridge"} |= "B2 storage"'`.

**A deletion's saving lands seven days later.** The bucket has one lifecycle rule,
`daysFromHidingToDeleting: 7`. A delete writes a hide marker, and B2 bills the hidden version until
the rule removes it. To measure the live figure, take the newest version of each name and skip the
ones whose `action` is `hide`.

**The operator can take the saving early, at the cost of the recovery week.** The operator
allows deleting a hidden version before the lifecycle rule removes it.
`scripts/backup/purge_hidden_versions.py` deletes every version of each Longhorn name whose current
version is a hide marker. A hidden block is still under its [Locked Backup Buckets](../0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) governance retention for
up to 7 days, so the delete bypasses it, and only the operator's master key holds
`bypassGovernance`. A purged prune cannot be undone. The dry run splits the listed total
into current, hidden, superseded and outside-the-prefix bytes, so it shows whether a purge
brings the bucket under the 80% line before anything is deleted.

To run it, read the master key without echoing it, then run the dry run from the primary
checkout:

```bash
read -r B2_KEY_ID && read -rs B2_APP_KEY && export B2_KEY_ID B2_APP_KEY
uv run python scripts/backup/purge_hidden_versions.py
```

If the hidden bytes explain the excess, run it again with `--apply`.

## Bucket immutability

The steps here start at 2. Step 1 was a test against a scratch bucket, described under
[Why it works this way](#why-it-works-this-way).

[Locked Backup Buckets](../0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) locks the B2 weekly bucket
with per-object Object Lock retentions and the R2 etcd snapshots with a bucket lock rule. It
leaves the R2 daily tier unlocked. The B2 bucket has file lock enabled and **no default
retention**: the daily sweep sets each object's retention. monitor-bridge's `b2_object_lock`
row reads the B2 setting once a day and fires `B2ObjectLockOff`, a warning, until steps 2 and
2a are both done. monitor-bridge's `r2_etcd_lock` row proves the R2 rule by its effect once a
day, and fires `R2EtcdLockNotHolding`, a warning, until step 3 is done. *The R2 lock canary*
below says how.

The steps below set the locks up, and are the record for setting them up again. The B2 locks are in
place: the sweep on 2026-12-26 extended 1166 of 1166 objects.

Every step is **operator-only**. A session holds no credential that can change a bucket, a
key, a Cloudflare token or a cluster object. Run each command as `ubuntu` on daniel-box, with
the `b2` command-line tool authorized by the account's master key. Never use the Longhorn
key, which the cluster holds.

### Step 2: enable file lock on the B2 weekly bucket

**This cannot be undone.** B2 never turns file lock off on a bucket once it is on. The
command sets no default retention, and none must ever be added: a default makes every weekly
backup fail.

```bash
b2 bucket update --file-lock-enabled daniel-server-kopia
```

```bash
b2 bucket get daniel-server-kopia
```

The second command's `fileLockConfiguration` must read `"isFileLockEnabled": true` and a
`defaultRetention` whose `mode` is `null`. `B2ObjectLockOff` clears within about an hour,
only once the Longhorn key can read the setting, which is step 2a. If the row reads
`key bypasses governance`, the Longhorn key holds `bypassGovernance`: mint a key without it,
then rotate `longhorn_b2_key_id` and `longhorn_b2_application_key`. If it reads
`default retention set`, remove the default at once with
`b2 bucket update --default-retention-mode none daniel-server-kopia`.

### Step 2a: let the Longhorn key read the bucket's lock setting

The `b2_object_lock` row and the daily sweep both read the lock setting with the Longhorn key
(`longhorn_b2_key_id`, which monitor-bridge mounts as `B2_PROBE_KEY_ID`). If that key lacks
`readBucketRetentions`, the row reads `lock unreadable` and the sweep prints
`declined: the key cannot read the bucket's Object Lock setting` whatever the bucket's state.
B2 cannot add a capability to a key, so mint a new one and rotate both SOPS keys to it.

Steps 2a and 2b share one key and one rotation, so the new key also holds
`writeFileRetentions`. Copy the live key's capabilities, which
`b2 key list --long` prints, and add the two the lock needs. That keeps every reader of the
key working through the rotation:

```bash
b2 key create --bucket daniel-server-kopia longhorn-weekly listBuckets,writeBuckets,readBuckets,listFiles,readFiles,shareFiles,writeFiles,deleteFiles,readBucketEncryption,writeBucketEncryption,readBucketLogging,writeBucketLogging,readBucketReplications,writeBucketReplications,readBucketNotifications,writeBucketNotifications,readBucketLifecycleRules,writeBucketLifecycleRules,readBucketRetentions,writeFileRetentions
```

Longhorn needs far fewer: a scratch key backed up and deleted with
`listBuckets,listFiles,readFiles,writeFiles,deleteFiles,readBucketRetentions`.

Then set `longhorn_b2_key_id` and `longhorn_b2_application_key` to the printed pair, as
[Rotating a value the cluster reads](../../deploy/secret-rotation.md#rotating-a-value-the-cluster-reads)
shows. Delete the old key with `b2 key delete` only after a weekly backup has completed with
the new one.

### Step 2b: give the daily sweep a key that can extend retention

**Until this step is done, no B2 object is locked.** With no default retention, the sweep is
the only thing that sets a lock, and it is blocked until the key it reads holds
`writeFileRetentions`. A green `b2_object_lock` row means the bucket is set up, not that any
object is locked. The sweep reads the Longhorn key: the operator chose it over a separate
sweep key, and
the [Locked Backup Buckets](../0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) record's *`writeFileRetentions` lets a leaked key lock objects for good* records the cost.
So step 2b is step 2a with `writeFileRetentions` added to the new key's list: one key and one
rotation. The new key must not hold `bypassGovernance`.

With the key in place, the `homelab-b2-retention` timer on daniel-box stops being blocked at its
next 07:30 UTC run. To confirm, read its line:

```bash
journalctl -t b2-retention --since today
```

It must read `b2-retention: extended N of N objects to <date>`, with the date 7 days ahead.

### What the daily sweep does

B2 counts a version's retention from its upload, and the bucket sets none at upload.
`scripts/backup/b2_extend_retention.py` sets every lock. Once a day it lists the current
objects under `longhorn/backupstore/volumes/` and sets each one's governance retention to now
plus `RETENTION_DAYS` (7). It skips each backup's `locks/` files. That locks a new block by
the next run, and keeps the base blocks that every retained weekly backup references locked,
however old their upload.

- **It costs about four Class C calls a day:** the authorize, the bucket read and one listing
  page per 1,000 objects. Each retention update is Class A, which B2 does not meter.
- **It sends an update again when B2 had the fault.** B2 answers a few updates in a thousand with a
  500 or a 503. The sweep tries those again after 30 seconds and after 2 more minutes, and only an
  object that every pass left refused fails the run.
- **It adds no storage.** It uploads nothing. A block that Longhorn prunes leaves the listing,
  so its lock lapses within 7 days, and the lifecycle rule removes it as before.
- **It declines and changes nothing** while the lock is off or unreadable. The
  `b2_object_lock` row reports both. A bucket default retention does not stop the sweep, but
  the row reports it, because it breaks every backup.
- **It is blocked** once the bucket is locked but the key lacks `writeFileRetentions`. It
  prints `b2-retention: blocked: the key lacks writeFileRetentions` and exits 1, so every run
  fails until either key from step 2b is in place.
- **The `b2-retention` host check watches it.** A run that exits non-zero runs once more a
  minute later and then posts to Discord. Only a good run writes the check's verdict, so
  `CheckNotReporting` pages a sweep with no good run for 26 hours. The `b2_object_lock` row
  does not read the sweep.

Longhorn's `full-backup-interval` was the other candidate, and [Locked Backup Buckets](../0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) records why it was
rejected: a full backup re-uploads every block as a new version, and the replaced versions
stay billed for a week, so the bucket would carry about two copies of the referenced set
against the 10 GB free tier.

### Step 3: lock the R2 etcd snapshot prefix

The bucket name is the SOPS key `r2_bucket`, so each command reads it from the primary
checkout. Authorize wrangler first. Its browser callback listens on daniel-box's port 8976,
so if your browser runs on another computer, open `ssh -L 8976:localhost:8976 daniel-box`
from that computer before you run it.

```bash
npx wrangler login
```

```bash
cd /home/ubuntu/server && npx wrangler r2 bucket lock add "$(sops -d --extract '["r2_bucket"]' secrets/values/r2_bucket.sops.env)" etcd-snapshots-7d etcd-snapshots/ --retention-days 7
```

```bash
cd /home/ubuntu/server && npx wrangler r2 bucket lock list "$(sops -d --extract '["r2_bucket"]' secrets/values/r2_bucket.sops.env)"
```

The list must show the one rule over `etcd-snapshots/`, for 7 days, and nothing over
`longhorn/` or over an empty prefix. A rule there would lock Longhorn's daily blocks, and R2
refuses a locked delete with a 409, so the daily prune would retry. The rule must stay
shorter than the 14 days k3s keeps its S3 snapshots, or R2 refuses k3s's prune too.

`R2EtcdLockNotHolding` clears within about an hour.

### The R2 lock canary

R2's S3 API cannot read a lock rule, and the Cloudflare permission that can is granted only
for a whole account. So monitor-bridge proves the rule by its effect with
the R2 key the cluster holds, rather than give a pod an account-wide token. Once a day, monitor-bridge's
`r2_etcd_lock` row (`k8s/roles/monitor-bridge/files/checks/r2.py:check_r2_etcd_lock`) does
three things under `etcd-snapshots/lock-canary-`:

1. It uploads today's canary, `lock-canary-<date>`, unless the listing already holds it. R2
    refuses to overwrite a locked object, so a restarted bridge must not upload twice.
1. It tries to delete the newest earlier canary younger than the lock, or today's on the
    first run. R2's 409 `ObjectLockedByBucketPolicy` means the rule holds. A delete that
    succeeds means no rule covers the prefix, and the row reads `lock missing`.
1. It deletes each canary dated more than 7 days back, which must succeed. A refusal means a
    lock over the prefix outlasts 7 days, and the row reads `lock outlasts its age`.

Any other 4xx answer from R2 fails the row as `request refused`. The row holds a passing verdict
for a day and a failing one for an hour, so a missing lock does not touch a canary every cycle. A 5xx or a 429
fails the row for one cycle only, and the next cycle probes again.

- **Each canary is zero bytes.** k3s lists every non-empty object under `etcd-snapshots/` as
  a ready snapshot (`pkg/etcd/s3/s3.go`, `ListSnapshots`, at v1.37.2+k3s1). A non-empty
  canary would read as a fresh snapshot to backup health's etcd check and hide a stale one.
- **No name matches `offbox-*`**, so k3s's retention never counts a canary, and the etcd drill
  never restores one.
- **It costs two Class A operations a day**: the listing and the upload. R2 does
  not bill a delete.
- **It does not read the rule's prefix list.** A rule widened over `longhorn/` passes the row,
  and `r2_usage` notices it only once Longhorn's retried prunes have spent the month's
  operations.

### Step 4: remove the test's scratch objects

The 2026-11-21 test under *Why it works this way* left scratch objects. The cluster holds no `lock-spike` volume or backup
target. The first three commands can run at any time:

```bash
sudo k3s kubectl -n longhorn-system delete volumes.longhorn.io lock-spike
```

```bash
sudo k3s kubectl -n longhorn-system delete backuptarget lock-spike
```

```bash
sudo k3s kubectl -n longhorn-system delete secret lock-spike-b2
```

After the locks expire, empty the bucket, then delete its key and the bucket. B2 refuses to
delete a bucket that holds any version, and refuses to delete a locked version:

```bash
b2 rm -r --versions b2://lock-spike-45841c6d
```

```bash
b2 key delete "$(b2 key list | awk '$2 == "lock-spike" {print $1}')"
```

```bash
b2 bucket delete lock-spike-45841c6d
```

If the key deletion prints a usage error, `b2 key list` has no `lock-spike` row, so the key is
already gone.

## Moving `livesync-data` onto the weekly tier

This is how a claim moves from `longhorn-nobackup` onto a backed-up class. `livesync-data` made
this move and sits on `longhorn`. Use the same steps, with its names replaced, for another claim.

A bound claim's `storageClassName` is immutable, and both Longhorn classes reclaim with
`Delete`. So the move to `longhorn` recreates the claim, and deleting the old claim would delete
the vault's server copy with it. A Flux apply of the new class to the old claim fails as
immutable, and a failed `livesync` revision writes the stateful hold. So the move takes two PRs
with an operator cutover between them:

- The first PR declares the claim's weekly shard in `k8s/services.yml` and sets
  `flux_suspend: true` in `k8s/roles/livesync/defaults/main.yml`. It keeps the
  `longhorn-nobackup` class, so its render matches the live claim. The suspend keeps Flux off
  `livesync` and `livesync-snapshot` while the operator works.
- The resume PR, the cutover's last step, sets `livesync_k8s_storage_class: longhorn` and
  removes `flux_suspend` in one commit. By then the live claim is on `longhorn`, so Flux
  applies a matching spec. The suspend and the class change never land together, because
  nothing orders the root's write of `spec.suspend` before the `livesync` Kustomization
  reconciles the same revision.

Run the cutover soon after the first PR lands. `FluxSuspended` warns after 24 hours, and arm 5
of the render-diff gates refuses any other PR whose render reaches `livesync` until the resume.
A resume PR that drops the suspend and keeps `longhorn-nobackup` fails
`tests/longhorn/test_every_longhorn_pvc_has_a_tier.py::test_every_backed_up_claim_is_on_longhorn_or_mid_cutover`.
A claim on a backup tier list that is not on `longhorn` is never backed up.

The longhorn-reconcile job leaves the old volume alone meanwhile. The volume sits in the
`no-backup` group, and the job takes a claim out of it only when the live claim is on
`longhorn` (`k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py:desired_labels`). Nothing
is uploaded from the old 2 MiB-block volume. The recreated volume takes the 16 MiB block size
([16 MiB Longhorn Blocks](../0008-16-mib-longhorn-blocks.md)).

The Obsidian clients keep their own copies of the vault throughout. Sync pauses while
`livesync` is at zero replicas, and the clients push what they changed once it is back.

Every step that writes is operator-only: it needs the k3s admin kubeconfig. Do not start the
cutover inside the Sunday no-promotion window, because the last step lands a PR.

1. Check that the suspend took hold. `uv run python scripts/diagnostics/probe.py landing` shows
   `last-good` at or past the merge that set `flux_suspend`, and its `suspended (Flux):` line
   names `livesync` and `livesync-snapshot`. A reset to an older `last-good` would resume
   `livesync` in the middle of the cutover.
1. Scale `deploy/livesync` to zero, and wait for its volume to detach:

    ```bash
    sudo k3s kubectl -n homelab scale deploy/livesync --replicas=0
    kubectl -n homelab get pvc livesync-data -o jsonpath='{.spec.volumeName}'
    cc-wait k8s-field -n longhorn-system volumes.longhorn.io/<pv> \
      '{.status.state}' --equals detached
    ```

    `<pv>` is the name the second command prints. Use it in every later step.
1. Keep the old volume when its claim goes. Set the PV's reclaim policy to `Retain`, delete
   the claim, then clear the PV's claim reference so a new claim can bind it:

    ```bash
    sudo k3s kubectl patch pv <pv> \
      -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
    sudo k3s kubectl -n homelab delete pvc livesync-data
    sudo k3s kubectl patch pv <pv> --type json \
      -p '[{"op":"remove","path":"/spec/claimRef"}]'
    ```

    The old volume is the fallback until the last step. It survives every step before that,
    so no separate snapshot is needed.
1. Create two claims. `livesync-data-old` binds the old volume, and `livesync-data` is a new,
   empty volume on `longhorn` with the spec the resume PR renders. Do not create it between
   03:17 and 03:30 UTC. A new `longhorn` volume sits in the daily group until the hourly
   reconcile at :17 moves it, and the daily job at 03:30 would leave a B2 backup that no
   job's retain prunes. Write this to a file and apply it with
   `sudo k3s kubectl apply -f <file>`:

    ```yaml
    apiVersion: v1
    kind: PersistentVolumeClaim
    metadata:
      name: livesync-data-old
      namespace: homelab
    spec:
      accessModes: [ReadWriteOnce]
      storageClassName: longhorn-nobackup
      volumeName: <pv>
      resources:
        requests:
          storage: 2Gi
    ---
    apiVersion: v1
    kind: PersistentVolumeClaim
    metadata:
      name: livesync-data
      namespace: homelab
    spec:
      accessModes: [ReadWriteOnce]
      storageClassName: longhorn
      resources:
        requests:
          storage: 2Gi
    ```

1. Copy the database files across with their ownership, and compare the two trees:

    ```bash
    sudo k3s kubectl -n homelab run livesync-copy --rm -it --restart=Never \
      --image=busybox:1.37 \
      --overrides='{"spec":{"containers":[{"name":"copy","image":"busybox:1.37","command":["sh","-c","cp -a /old/. /new/ && du -s /old /new && ls -lan /new"],"volumeMounts":[{"name":"old","mountPath":"/old"},{"name":"new","mountPath":"/new"}]}],"volumes":[{"name":"old","persistentVolumeClaim":{"claimName":"livesync-data-old"}},{"name":"new","persistentVolumeClaim":{"claimName":"livesync-data"}}]}}'
    ```

    The two `du` totals should match, and the files should keep the CouchDB uid.
1. Check the new volume. Its `spec.backupBlockSize` reads `16777216`. Within the hour,
   longhorn-reconcile labels it `recurring-job-group.longhorn.io/weekly-backup-d0`:

    ```bash
    kubectl -n homelab get pvc livesync-data -o jsonpath='{.spec.volumeName}'
    kubectl -n longhorn-system get volumes.longhorn.io <new pv> \
      -o jsonpath='{.spec.backupBlockSize} {.metadata.labels}'
    ```

1. Resume `livesync` with a PR that edits `k8s/roles/livesync/defaults/main.yml`: it sets
   `livesync_k8s_storage_class: longhorn` and removes `flux_suspend`. The same PR adds
   `("homelab", "livesync-data"): ("longhorn", "2Gi")` to `_KNOWN_CLAIMS` in
   `tests/k8s/workloads/test_k8s_claims.py`. Land it with `land.sh`. Flux applies a claim that
   matches the live one and restores `replicas: 1`, and the `livesync-snapshot` Job snapshots
   the new volume first. Open Obsidian on one device and confirm that it syncs.
1. Delete the old volume. Set its reclaim policy back to `Delete`, then delete its claim, which
   deletes the PV and the Longhorn volume:

    ```bash
    sudo k3s kubectl patch pv <pv> \
      -p '{"spec":{"persistentVolumeReclaimPolicy":"Delete"}}'
    sudo k3s kubectl -n homelab delete pvc livesync-data-old
    ```

The move is finished once the first Sunday backup of `livesync-data` has completed and
`probe.py b2-longhorn` shows data blocks for its volume.

If the copy fails, the old volume is untouched under `livesync-data-old`. Every client still
holds the vault, so LiveSync's "Rebuild everything" from one client is the last fallback.

## When a backup alert fires

| Alert | What it means | Where to look |
|---|---|---|
| `B2Unreachable` | B2 refuses the key, or a transaction cap is spent. A cap denial looks like data loss, so check the caps first. A spent cap resets at 00:00 UTC, and the `longhorn-seed` CronJob then repeats an overdue weekly backup. monitor-bridge logs in to B2 at most every 30 minutes, so the alert clears late. | The console's *Caps & Alerts* page |
| `B2FreeTierHeadroomLow` | The bucket is over 80% of 10 GB. A drain is nearly free, but a prune pays per deleted backup. | *Stored bytes* above |
| `B2ObjectLockOff` | File lock is off or unreadable, the bucket has a default retention, or the key can bypass governance. | *Bucket immutability* above |
| `R2EtcdLockNotHolding` | The R2 lock over `etcd-snapshots/` is missing or outlasts 7 days. | *The R2 lock canary* above |
| `R2FreeTierHeadroomLow` | A month's storage or operations passed 80% of R2's free tier, or Cloudflare gave no number for them. R2 has no cap. | The Cloudflare dashboard |

## Why it works this way

- **2026-08-12.** B2's caps tripped a fifth time, and the operator declined to raise them, so the
  usage had to fit. Since 2026-08-16 every B2 volume backs up weekly.
- **2026-08-17.** An over-retention backlog had re-tripped the cap on four re-arms in a row. The
  operator drained it directly and lowered the weekly `retain` from 4 to 2.
- **2026-09-02.** The 10 GB storage cap fired while transactions were far below their limit.
- **2026-11-21.** A test against a scratch bucket showed that a governance default retention fails
  the first backup at its `locks/*.lck` upload, with `Content-MD5 OR x-amz-checksum- HTTP header is
  required for Put Object requests with Object Lock parameters`. Longhorn's S3 client sends neither
  header. With file lock on and no default, backups completed and hand-set retentions survived
  backup and backup-volume deletion
  ([the test](https://github.com/DanielH2018/server/issues/9699#issuecomment-7065073692)). So the
  sweep sets each retention, and a new block stays unlocked for up to one day.
