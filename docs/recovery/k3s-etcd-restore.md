# Restoring the k3s Control Plane

This restore puts the cluster's own database on daniel-box back to an etcd snapshot.
**It rolls the whole cluster back to the snapshot's moment.** The steps, in order:

1. [Find a snapshot](#listing-what-is-available).
2. [Run the gates](#the-gates-before-stopping-k3s) before you stop k3s.
3. [Restore, then rejoin daniel-server and daniel-pi5](#restoring).
4. [Check the cluster](#after-the-restore).

**A new or rebuilt machine also needs the saved cluster token** ([Break Glass](break-glass.md)
item 2). Without it, a snapshot restores nothing.

**While daniel-server is alive, do not rebuild the cluster from the repo.** The snapshot names the
volume copies on daniel-server's disk ([Restore or rebuild](#restore-or-rebuild)).

## Listing what is available

Two commands list the off-box snapshots. Which one works depends on whether k3s is running.

### Listing while k3s is running

```bash
sudo -i
set -a; . /etc/rancher/k3s/etcd-s3.env; set +a
k3s etcd-snapshot list --etcd-s3 \
  --etcd-s3-bucket "$ETCD_S3_BUCKET" --etcd-s3-endpoint "$ETCD_S3_ENDPOINT" \
  --etcd-s3-folder etcd-snapshots --etcd-s3-region auto
```

`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` come from the env file, so no key ever goes on the
command line.

Every `k3s etcd-snapshot` call on daniel-box uses the long flag names. `k3s etcd-snapshot` also
reads `/etc/rancher/k3s/config.yaml.d/50-homelab.yaml`, and it refuses a short form of a key that
file sets: `--s3` fails with `Cannot use two forms of the same flag: etcd-s3 s3`. The explicit
`--etcd-s3-*` values make k3s ignore the `etcd-s3-config-secret` the drop-in names.

### Listing while k3s is stopped

`k3s etcd-snapshot list` lists through a running k3s server's supervisor API, so it cannot list
once k3s is stopped. It fails before it reaches S3. On v1.37.1+k3s1 a closed `--etcd-server` port
gives this error:

```text
level=fatal msg="Error: failed to get CA certs: Get \"https://127.0.0.1:1/cacerts\": dial tcp 127.0.0.1:1: connect: connection refused"
```

To list with no k3s server, send R2 a SigV4 `ListObjectsV2` request. The weekly drill guest has
no k3s server and lists the same way, in `hosts/components/hypervisor/files/etcd-drill-guest-run.sh`.

```bash
sudo -i
set -a; . /etc/rancher/k3s/etcd-s3.env; set +a
printf 'user = "%s:%s"\n' "$AWS_ACCESS_KEY_ID" "$AWS_SECRET_ACCESS_KEY" |
  curl -fsS --max-time 300 -K - --aws-sigv4 "aws:amz:auto:s3" \
    "https://${ETCD_S3_ENDPOINT}/${ETCD_S3_BUCKET}/?list-type=2&prefix=etcd-snapshots/offbox-" |
  grep -o '<Key>etcd-snapshots/offbox-[^<]*</Key>' |
  sed 's|<Key>etcd-snapshots/||; s|</Key>||' |
  LC_ALL=C sort
```

The command prints one bare name per line, with the newest last. That name is the value
`--cluster-reset-restore-path` takes with `--etcd-s3`. The credentials reach curl on stdin, so no
key goes on the command line.

The operator ran this block on daniel-box on 2026-11-05 with k3s running. The error above comes from
a scratch data-dir and a closed port, and
[#7106](https://github.com/DanielH2018/server/issues/7106) tracks reading it against port 6443.

## The gates — before stopping k3s

Three conditions decide whether the snapshot you are about to restore is a backup at all.
Gate 1 reads a stamp that the daily check writes. Gate 2 reads the stamp you wrote when you took the
token copy. Gate 3 reads the cluster's own record of the snapshot you name. They run as one script, in order, and the exit code names the
first gate that refused (the shape `docs/recovery/upgrades/k3s-upgrade.md` set):

```bash
uv run python scripts/deploy_tools/runbook_gates.py etcd-restore <snapshot-name>
```

The snapshot name is the one from *Listing what is available* above, so the gates grade the
snapshot you actually restore. For a local snapshot, pass the file's name without its directory.
Exit 0 means all three passed; exit 1, 2 or 3 is the gate that failed and the script
prints what it found; exit 69 means gate 3 could not ask the cluster, which is not a verdict on
the snapshot (see the note under gate 3). Run it on daniel-box, before `systemctl stop k3s` —
gate 3 needs the API server up.

1. **The off-box listing leg is proven.** The daily check's stamp
   (`/var/lib/etcd-restore-drill/last-success-list-only`) must say `mode=list-only` and be
   younger than eight days — the credentials, bucket and folder worked, and the listing
   returned real snapshots. A stale stamp means that the listing has failed, or R2 has given no
   answer, for a week. Find out why before trusting the bucket.
2. **The cluster token has an off-box baseline.** `/var/lib/homelab/etcd-token.sha256` must
   exist — see *Baseline the drift stamp when you take the copy* below. The stamp is root-only,
   so the gate checks that it exists; whether the live token still matches it is the daily
   cron's verdict, in `CheckFailed` for `etcd-snapshot-offbox`. A missing stamp means no baseline was
   ever taken, and every snapshot since 2026-08-20 is undecryptable without that copy.
3. **The snapshot you named exists and the cluster calls it restorable.** k3s records every
   local and S3 snapshot as an `ETCDSnapshotFile`; the gate matches `spec.snapshotName` against
   the name you passed and refuses anything whose `status.readyToUse` is not `true`. It also
   refuses a name containing `/` before it asks the cluster, because the cluster records names
   and a path matches none of them. An unknown name is reported with the snapshots the cluster does record, which
   separates a typo from a bucket k3s has not reconciled into CRs. The commands under *Listing
   what is available*, run as root, read the bucket itself. The read needs `k3s.cattle.io` in
   `k3s_readonly_crd_api_groups`; without it the gate exits 69 on a Forbidden.

   **This gate runs daily, unlike gates 1 and 2.** The daily check on daniel-box runs
   `runbook_gates.py etcd-restore --gate 3` against the snapshot it just listed, and treats any
   non-zero exit — 69 included — as a failed listing. So a k3s change to the
   `ETCDSnapshotFile` CR, or a loss of the read-only ServiceAccount's access to it, fires
   `CheckFailed` within about a day rather than waiting for the day you read this page. The
   check cannot run gates 1 and 2: gate 1 reads the stamp that check writes, and gate 2's stamp
   is taken by hand.

   **Exit 69 is the expected path when the API server is already down**, which is a large
   share of the reasons to be reading this page at all. It means gate 3 could not look, not
   that the snapshot is bad. Gates 1 and 2 are the ones that still bind — they read daniel-box,
   not the cluster, and the script prints them before it reaches gate 3. Proceed on those two.

   To confirm the name, use the command under *Listing what is available* that matches k3s's
   state. An API server can be down while the k3s process still runs, and then
   *Listing while k3s is stopped* is the one that answers: it needs only R2 and the env file.
   The other command's explicit `--etcd-s3-*` flags make k3s ignore `etcd-s3-config-secret`,
   which a bare `--etcd-s3` would read from the cluster.

## Restoring

Single-server cluster, so this is a `--cluster-reset` restore on daniel-box. **It rolls the whole
cluster back to the snapshot's moment** — anything created since is gone.

**First mask the two timers that restart or replace k3s unattended**, so neither fires while
k3s is stopped or half restored. `homelab-k3s-restart.timer` would restart the unit inside its
window, and `homelab-updater.timer` installs package changes that reach it. Mask them before the
stop, and unmask them only once the checks under *After the restore* pass. Do not start the
restore on a weekday between 11:32 and 11:40 (host time) without masking first.

```bash
sudo systemctl mask --now homelab-k3s-restart.timer homelab-updater.timer
```

**On a rebuilt host, put the saved token in place next**, if it is not there yet:

```bash
sudo install -D -m 0600 <token copy> /var/lib/rancher/k3s/server/token
```

The restore commands read the file into `K3S_TOKEN`, so the value never appears on a command line
or in shell history. A restore that fails can leave a token that k3s made up in that file. Before
a retry on a rebuilt host, run that `install` command again, and run the `K3S_TOKEN` lines again.

Then stop k3s and restore:

```bash
sudo systemctl stop k3s
sudo -i
set -a; . /etc/rancher/k3s/etcd-s3.env; set +a
K3S_TOKEN="$(cat /var/lib/rancher/k3s/server/token)"
export K3S_TOKEN

k3s server \
  --cluster-reset \
  --cluster-reset-restore-path=<snapshot-name-from-the-list> \
  --etcd-s3 \
  --etcd-s3-bucket "$ETCD_S3_BUCKET" --etcd-s3-endpoint "$ETCD_S3_ENDPOINT" \
  --etcd-s3-folder etcd-snapshots --etcd-s3-region auto
```

`k3s server` also reads `/etc/rancher/k3s/config.yaml.d/50-homelab.yaml`, which sets `etcd-s3:
true` and `etcd-s3-config-secret`. The explicit `--etcd-s3-*` flags above make k3s
ignore that Secret, which a restore could not read anyway.

To restore from one of the 28 local snapshots instead, pass `--etcd-s3=false` and no other S3
flag. While S3 is enabled, k3s fetches `--cluster-reset-restore-path` from S3. With only the
config Secret it fails with `cannot use S3 config secret when restoring snapshot`.

A local restore passes the snapshot's full path, and gate 3 checks the name at the end of it. k3s
v1.37.4 opens that path as given. k3s v1.36 joined it onto `db/snapshots` a second time, so the
full path fails there. The full drill passed with this form on 2026-12-29. The weekly drill runs
the S3 form above:

```bash
sudo -i
K3S_TOKEN="$(cat /var/lib/rancher/k3s/server/token)"
export K3S_TOKEN
k3s server \
  --cluster-reset \
  --cluster-reset-restore-path=/var/lib/rancher/k3s/server/db/snapshots/<local-snapshot-name> \
  --etcd-s3=false
```

Either command restores and exits — it does not stay running. Then, from the `ubuntu` shell or
the root shell:

```bash
sudo systemctl start k3s
```

**daniel-server (the agent) must then rejoin.** A cluster reset changes the cluster's identity;
the agent's cached credentials no longer match. On daniel-server:

```bash
sudo systemctl stop k3s-agent
sudo rm -rf /var/lib/rancher/k3s/agent/client-*.crt /var/lib/rancher/k3s/agent/client-*.key
sudo systemctl start k3s-agent
```

If it does not rejoin, check the agent's env file on daniel-server,
`/etc/systemd/system/k3s-agent.service.env`. Its `K3S_URL` names daniel-box's `server_ip`, and its
`K3S_TOKEN` matches the server token in `docs/recovery/break-glass.md` item 2. Correct either value with
`sudoedit`, then restart `k3s-agent`. A rerun of `hosts/bootstrap-host.sh` does not help here: it
skips the installer on a node where k3s is installed, so it never rewrites that file.

**daniel-pi5 is an agent too.** Run the same three commands on it
(`ssh ubuntu@daniel-pi5.lan`). If it does not rejoin, check the
same env file on daniel-pi5.

[Rebuilding a cluster node](../deploy/host-packages.md#rebuilding-a-cluster-node) in
`docs/deploy/host-packages.md` covers a replacement host on the package path, either node.

## After the restore

1. `kubectl get nodes` — all three nodes Ready.
2. `kubectl get pods -A | grep -v Running` — Longhorn's CSI plane comes back before anything
   with a PVC can start.
3. Longhorn UI — volumes attached and `healthy`, or `degraded` while a replica rebuilds. A
   `faulted` volume can still have its data on daniel-server's disk, so read
   [Does daniel-server hold a usable copy?](longhorn-disaster-recovery.md#does-daniel-server-hold-a-usable-copy)
   before you delete it. Restore from the Longhorn backup only when no usable copy is left, by
   [Restoring a volume under its own name](longhorn-disaster-recovery.md#restoring-a-volume-under-its-own-name).
   The delete also removes the PV and the claim, so Flux and the app stop first.
4. Let Flux reconcile anything the snapshot predates. The snapshot holds Flux's controllers,
   its sync objects and every Kustomization, so Flux follows `prod` again once the API
   server answers. When `flux-system` is missing or broken, install Flux by
   [Bootstrapping Flux on a rebuilt cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster) in `docs/deploy/flux-deploy-plane.md`, and when
   a sync object is broken, take *Recovering Flux by hand* there.
5. Check for resurrected objects. A restore can bring back objects that were deliberately
   retired between the snapshot and now. Flux's `prune: true` removes one that the restored
   Kustomization inventory names once the bundle stops declaring it. An object that no inventory
   names stays, so read `kubectl get ingressroute,deployment -A` for a retired name.

Last, unmask the two timers once steps 1 to 4 pass, and start them so the next window and the next
update run on schedule:

```bash
sudo systemctl unmask homelab-k3s-restart.timer homelab-updater.timer
sudo systemctl start homelab-k3s-restart.timer homelab-updater.timer
```

## What a snapshot covers

An etcd snapshot is the cluster's **object store**: Deployments, Services, Secrets, ConfigMaps,
CRs, and the PVC objects with their volume bindings. It is **not** the contents of those volumes.

| Loss | Restored from |
|---|---|
| Cluster objects (a bad delete, a corrupted etcd, daniel-box's disk) | the etcd snapshot, here |
| PVC *contents* (the data inside a volume) | the replica on a surviving node when there is one, otherwise Longhorn backups — B2 by default, R2 for the daily tier (`longhorn-disaster-recovery.md`, *Two targets*) |

When daniel-box is dead and daniel-server survives, restore the snapshot first: it names the volume
copies on daniel-server's disk. When both are gone, restore no snapshot. Build a new cluster from the
repo by
[the total-loss procedure](longhorn-disaster-recovery.md#procedure-fresh-host-total-loss).

## The Secrets need the cluster token as well as a snapshot

`--secrets-encryption` is armed (`k3s_server_config` in `hosts/components/k3s-server/component.yml`), so
k3s stores Secrets in etcd encrypted. The key is in the snapshot, inside a blob that k3s encrypts with
the cluster token, beside the CA certificates.

**The file that must survive daniel-box is therefore `/var/lib/rancher/k3s/server/token`.** Without the
token nothing in the blob decrypts, so a rebuilt host restores *nothing*, not merely Secrets. No file
under `secrets/values/` holds it.

**Out-of-band copy taken 2026-08-23**, in the operator's password manager. No check can assert that the
copy still exists, so this dated line is the only record. To verify the copy without exposing it,
compare the hashes:

```bash
sudo sha256sum /var/lib/rancher/k3s/server/token   # compare against the saved copy's hash
```

The token changes only on a deliberate rotation. **After a rotation, copy the token again first**, then
update the date above.

Keep the copy somewhere that is neither daniel-box's disk nor the R2 bucket that holds the snapshots. A
token beside the snapshot exposes every homelab credential in it.

- **Restoring onto daniel-box with its disk intact**: the token file is already there.
- **Restoring onto a rebuilt or replacement host**: supply the token in `K3S_TOKEN`, as
  *Restoring* below does. The file at `<data-dir>/server/token` is not enough. Without
  `K3S_TOKEN`, `--cluster-reset` only checks that the file exists, then mints a random token and
  writes it over the file. `--token-file` does not satisfy the check either (measured twice,
  2026-08-22; see the header of `hosts/components/hypervisor/files/etcd-drill-guest-run.sh`).

Snapshots taken before 2026-08-20 hold no encrypted Secrets and restore without the token.

### Baseline the drift stamp when you take the copy

`etcd-token-drift.sh` compares the live token with a stamp every day. It reports DOWN when they
differ, and it reports a missing baseline until the stamp exists.

Run this on daniel-box **at the same moment you save the token to the password manager**, and only
then:

```bash
sudo sh -c 'sha256sum /var/lib/rancher/k3s/server/token | awk "{print \$1}" \
  | install -m 0600 -D /dev/stdin /var/lib/homelab/etcd-token.sha256'
```

**No package or unit writes this file, and none may be added.** A unit that creates the stamp from
the live token would remove the mismatch before the daily check could report it. Re-run the command
by hand after a deliberate rotation, once the new token is copied.

The stamp proves *unchanged since stamped*. It does not prove the off-box copy is still readable,
still in the password manager, or still correct — a green arm is not a reason to skip re-copying.

## Restore or rebuild

Rebuilding from the repo is the other recovery path. **It is the wrong one for a dead daniel-box
while daniel-server survives.** Restore the snapshot first there, because it holds the Longhorn
objects that name every volume copy on daniel-server's disk. A cluster built from the repo knows
none of those copies, so its volumes would come from backups up to a week old, or from none.
[daniel-box is dead, daniel-server survives](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives)
has the order: restore the snapshot, rejoin daniel-server, read its replicas, and use a backup only
for a volume with no usable copy. Nobody has rehearsed that order on the real servers.

When no volume copy survives, build a new cluster from the repo, which is the source of truth.
`hosts/bootstrap-host.sh` installs the host package and k3s,
then Flux applies every workload ([Bootstrapping Flux on a rebuilt
cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster)). That path does not
bring back an object that the repo does not declare. To look one up, open the snapshot later in a
throwaway guest.

## Where the snapshots are

- Local, k3s's own schedule: `/var/lib/rancher/k3s/server/db/snapshots/`, 00:00 and 12:00.
  Each one is compressed and named `offbox-*`, and 28 are kept (`etcd-snapshot-retention`). The
  same count is kept off-box. The flags are the `etcd-snapshot-*` keys of `k3s_server_config` in
  `hosts/components/k3s-server/component.yml`.
- Off-box, on R2 at `s3://<r2_bucket>/etcd-snapshots/`. k3s's own schedule uploads each 00:00
  and 12:00 snapshot. It reads every S3 value from the `k3s-etcd-snapshot-s3-config` Secret in
  `kube-system`, which the `longhorn-backup` role renders. To disarm the upload, set `etcd-s3:
  false` in `k3s_server_config`. Each is named `offbox-<node>-<unix-timestamp>.zip`. It is
  compressed, and the extension is literally `.zip`. The name matters: with `--etcd-s3`,
  `--cluster-reset-restore-path` takes that bare name. A local restore takes the file's full path
  (*Restoring* above).
- Credentials for a restore: `/etc/rancher/k3s/etcd-s3.env` on daniel-box (0600 root), a package link to the file `homelab-secrets` renders
  from the `r2_*` SOPS secrets. `hosts/components/k3s-host-checks/component.yml` declares it.
  The Secret cannot serve a restore, because a restore runs when the API may be gone.

Native retention counts every S3 entry under the `offbox-daniel-box` name prefix, and it prunes the
oldest first.

Check 12 of `longhorn-backup-health` watches the upload. It reports DOWN when the newest ready S3
snapshot is older than the schedule's period plus two hours (14 hours), when none exists, or
when the drop-in's `etcd-s3` is false, missing or unreadable.

The `CheckFailed` and `CheckNotReporting` alerts for `etcd-snapshot-offbox` (read from the
node_exporter textfile verdict of `etcd-token-drift.sh`, the daily token comparison) plus the
`etcd-snapshot-offbox` Healthchecks.io check cover that comparison. `healthchecks-io-deadman.md` has
the schedule and the grace of that check.

## The full drill runs weekly in a throwaway guest

- **It proves** that the newest off-box snapshot is complete, that the pinned k3s version reads it, that
  the object graph comes back, and that an agent with the cluster token joins the restored server.
- **It does not prove** that daniel-server rejoins under its own node name and node password, that
  Longhorn reattaches its volumes, or that a restore works on a replacement host. Those steps are
  unverified ([#12780](https://github.com/DanielH2018/server/issues/12780)).
- **It does not cover daniel-box's k3s settings file**, which turns S3 on through a cluster Secret. The
  guest has no such file. The restore command's explicit `--etcd-s3-*` flags make k3s ignore the Secret.
- **To run it by hand** on daniel-server: `sudo systemctl start homelab-etcd-restore-drill.service`. Read
  it with `journalctl -u homelab-etcd-restore-drill`.
- **The evidence** is on daniel-server: `/var/lib/etcd-restore-drill/last-success-full` records the latest
  pass, and `/var/log/etcd-restore-drill/<run-id>/` holds each run's logs.
- **A test restore beside a running k3s fails**, because `k3s server --cluster-reset` assumes that it is
  the only k3s on the host.

`homelab-etcd-restore-drill.timer` starts the drill every Tuesday at 15:20 UTC. In the guest, k3s
downloads the snapshot from R2 with the flags [Restoring](#restoring) gives. A daily check on
daniel-box (`homelab-etcd-token-drift.timer`, 02:45 UTC) proves the listing and gate 3, and tests the
[bucket lock](../adr/0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md). `CheckFailed` and
`CheckNotReporting` name the drill `etcd-restore-drill-vm`, the listing `etcd-restore-drill-list-only`
and the lock `etcd-snapshot-lock`.
`hosts/components/hypervisor/docs/hypervisor-libvirt-internals.md` describes how the weekly drill works.
