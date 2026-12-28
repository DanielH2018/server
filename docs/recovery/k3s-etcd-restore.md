# Restoring the k3s Control Plane

**The restore is drilled.** `etcd-restore-drill-vm` restores the newest off-box snapshot in a
throwaway guest on daniel-server every month (*The full drill runs monthly in a throwaway guest*
below). The first full pass, on 2026-09-11, restored `offbox-daniel-box-1789094702.zip`
and served its object graph — 8 namespaces, 72 Deployments, 45 PVCs, 48 CRDs, 51 Secrets — in 50
seconds end to end.

A weekly `--list-only` drill on daniel-box (armed by `k3s_etcd_restore_drill_armed`) proves the listing leg. Its unit writes the
`etcd-restore-drill-list-only` textfile verdict after every run.
`CheckFailed` pages on a failed run, and `CheckNotReporting` pages when no run has reported for 8
days. The two alerts name the weekly check `etcd-restore-drill-list-only` and the monthly drill
`etcd-restore-drill-vm`.

The monthly drill also exercises the agent handshake against a restored server. A second
throwaway guest joins the restored scratch server as a k3s agent, under a node name the snapshot
does not hold. The drill passes only once that Node registers.

No drill exercises the other steps after the object graph comes back: daniel-server rejoining
under its own node name and node password, the Longhorn reattach, and the restore onto a
replacement host rather than into a scratch data-dir. Those steps are unverified until a real
restore runs ([#12780](https://github.com/DanielH2018/server/issues/12780)).

A scratch restore alongside the running k3s does not work: `k3s server --cluster-reset`
assumes it is the only k3s on the host. The header of `scripts/backup/etcd_restore_drill.sh`
records the five obstacles found, including how k3s reads `--cluster-reset-restore-path` and
the port layout of the isolation flags. The full drill therefore runs in a throwaway guest
(below). A real restore on daniel-box under a scheduled outage would also prove daniel-server's
own rejoin and the Longhorn reattach, and it has never been done.

## The full drill runs monthly in a throwaway guest

`hosts/components/hypervisor` ships `etcd-restore-drill-vm` on daniel-server,
and `homelab-etcd-restore-drill.timer` runs it as root on the first day of each month, 11:20 UTC (the `etcd-restore-drill-vm` entry in that component's `component.yml`). One run:

1. builds two transient libvirt guests (2 GiB / 2 vCPU / 20 G each) from the same pinned cloud
   image as the staging guest, on the staging network and behind its egress fence. `etcd-drill`
   runs the restore. `etcd-drill-agent` joins it as a k3s agent, and it takes a dynamic DHCP
   lease that the orchestrator reads back from libvirt. The fence leg dials from each guest
   before either holds a credential, so each reaches R2 and nothing on the LAN;
2. copies into `etcd-drill` daniel-server's own `k3s` binary, the cluster token (daniel-server's
   `K3S_TOKEN`, which is the server token — k3s writes the same value to `token` and
   `node-token` when no `--agent-token` is set) and the R2 env file, at the paths
   `etcd_restore_drill.sh` reads. `etcd-drill-agent` gets the binary and the token, as a systemd
   environment file, and no R2 credential;
3. starts `k3s agent` in `etcd-drill-agent` against the drill guest's scratch server, with
   `--node-name etcd-drill-agent` and `--disable-apiserver-lb`. The agent retries until the
   scratch server answers, and the second flag keeps it off the daniel-box address that the
   restored `kubernetes` endpoints still name;
4. lists the bucket with a SigV4 `ListObjectsV2` to name the newest `offbox-*` snapshot,
   downloads that object with a SigV4 GET, and runs the drill against it with
   `--local-snapshot` and `--await-agent etcd-drill-agent`. The guest cannot use the drill's own
   S3 mode for either half: `k3s etcd-snapshot list` lists through a running k3s server's
   supervisor API (since k3s 1.29) and there is no server in the guest, and the S3 path
   doubling (see the script header) makes the local-file form the working one for the restore.
   After the object graph passes, the drill waits for Node `etcd-drill-agent` to register,
   and fails if any restored pod is bound to it. Both k3s stages run with
   `--disable-scheduler`, so none is;
5. pulls the drill's stdout, `restore.log`, `server.log` and the agent's journal (`agent.log`)
   out to `/var/log/etcd-restore-drill/<run-id>/` on daniel-server (pruned after 400 days),
   then destroys both guests and deletes their disks — pass or fail, so no restored etcd
   database, token copy or credential outlives a run;
6. stamps `/var/lib/etcd-restore-drill/last-success-full` on daniel-server and writes the verdict
   to the `etcd-restore-drill-vm` textfile. `CheckFailed` (critical for this check) reads the verdict,
   and `CheckNotReporting` reads the file against a deadline
   of 35 days, the longest month plus four days.

To run it by hand on daniel-server: `sudo systemctl start homelab-etcd-restore-drill.service`, and
read it with `journalctl -u homelab-etcd-restore-drill`. It takes a lock,
so a run that overlaps the timer refuses rather than building a second pair of guests.

What this proves: everything the script header says. The off-box snapshot is complete and
readable by this k3s version, and its object graph comes back. An agent holding the cluster
token also joins the restored server: it trusts the restored CA through the token's hash, and
the restored server issues its certificates.

What it does not prove: daniel-server rejoining under its own name, which is the path the
*Restoring* section takes. That rejoin also checks the node password that the restored
`daniel-server.node-password.k3s` Secret holds, and it needs the stale client certificates
removed. The drill's agent cannot take that name: its kubelet would start every restored pod
bound to daniel-server, with real credentials and internet egress. The drill does not prove
the Longhorn reattach or a restore onto a replacement host either. Only a real restore
(*Restoring* below) does. The weekly `--list-only` drill on daniel-box and its textfile verdict
are unchanged.

The stamp `/var/lib/etcd-restore-drill/last-success-full` on daniel-server records the latest
pass, and each run's logs sit under `/var/log/etcd-restore-drill/<run-id>/`.

## What these snapshots do and do not cover

An etcd snapshot is the cluster's **object store**: Deployments, Services, Secrets, ConfigMaps,
CRs, and the PVC objects with their volume bindings. It is **not** the contents of those volumes.

| Loss | Restored from |
|---|---|
| Cluster objects (a bad delete, a corrupted etcd, daniel-box's disk) | the etcd snapshot, here |
| PVC *contents* (the data inside a volume) | the replica on a surviving node when there is one, otherwise Longhorn backups — B2 by default, R2 for the daily tier (`longhorn-disaster-recovery.md`, *Two targets*) |

A full rebuild needs both, **etcd first**: restore the objects so the PVCs exist, then bring the
volumes back into them.

### Since 2026-08-20, a snapshot alone cannot give you the Secrets back — the CLUSTER TOKEN is what must survive

`--secrets-encryption` is armed (`k3s_server_config` in `hosts/components/k3s-server/component.yml`), so Secrets are stored
in etcd encrypted with a key held at `/var/lib/rancher/k3s/server/cred/encryption-config.json` on
daniel-box.

**That key IS in the snapshot.** k3s stores the bootstrap set's file *contents* in the datastore under `/bootstrap`,
encrypted with the cluster token — `ControlRuntimeBootstrap` includes `EncryptionConfig`
(`pkg/daemons/config/types.go`), `ReadFromDisk` reads each path's bytes into `File.Content`
(`pkg/bootstrap/bootstrap.go`), and `pkg/cluster/storage.go` describes the blob as "CA certs and
keys, encryption passphrases, etc — encrypted with the join token." `secrets-encrypt rotate-keys`
calls `cluster.Save`, so the stored copy tracks rotations. `k3s_version` in the
`system-upgrade` role's defaults pins the running release, and the monthly drill guest has no
key of its own, so a bump that broke decryption from the blob would fail the drill. An etcd snapshot is an unfiltered
datastore image, so it carries that blob.

**The artifact that has to survive daniel-box is therefore `/var/lib/rancher/k3s/server/token`,
not `encryption-config.json`.** Without the token nothing in the blob decrypts — CA certs, service
key and encryption config alike — so a rebuilt host restores *nothing*, not merely Secrets. It is
not in this repo: no file under `secrets/values/` holds it.

**Out-of-band copy taken 2026-08-23** — the operator's password manager. That is the whole fix for
the failure mode, and it is deliberately not machine-checkable: no automated check asserts the
copy still exists, so this dated line is the only record. Re-verify by hash rather than by eye,
which exposes nothing:

```bash
sudo sha256sum /var/lib/rancher/k3s/server/token   # compare against the saved copy's hash
```

The token changes only on a deliberate rotation, so the copy stays valid until one happens. **If
you ever rotate it, this line is stale the moment you do** — re-copy first, then update the date.

### Baseline the drift stamp when you take the copy

Whether the copy still *exists* is not machine-checkable, as above. Whether the LIVE token still
matches what you copied is a hash comparison, and `etcd-token-drift.sh` makes it daily: it reports
DOWN when the live token no longer matches the stamp, because a snapshot nobody can
decrypt is not a backup. Until the stamp exists the arm reports the baseline as missing, which is
the correct reading — the restore path is unproven until you take the copy.

Run this on daniel-box **at the same moment you save the token to the password manager**, and only
then:

```bash
sudo sh -c 'sha256sum /var/lib/rancher/k3s/server/token | awk "{print \$1}" \
  | install -m 0600 -D /dev/stdin /var/lib/homelab/etcd-token.sha256'
```

**No package or unit writes this file, and none may be added.** A unit that creates the stamp from
the live token would cure the mismatch before the daily arm could report it, turning the check
into a tautology on any host that lost its stamp — the same reason the hash is not recorded in
`host_vars`. Re-run the command by hand after a deliberate rotation, once the new token is copied.

The stamp proves *unchanged since stamped*. It does not prove the off-box copy is still readable,
still in the password manager, or still correct — a green arm is not a reason to skip re-copying.

- **Restoring onto daniel-box with its disk intact**: nothing changes, everything is already there.
- **Restoring onto a rebuilt or replacement host**: supply the token in `K3S_TOKEN`, as
  *Restoring* below does. The file at `<data-dir>/server/token` is not enough. Without
  `K3S_TOKEN`, `--cluster-reset` only checks that the file exists, then mints a random token and
  writes it over the file. `--token-file` does not satisfy the check either (measured twice,
  2026-08-22; see `scripts/backup/etcd_restore_drill.sh`).

This is the trade the encryption buys: the daily snapshot in R2 no longer carries every homelab
credential in plaintext, and in exchange the token becomes a second thing that has to survive
daniel-box. Keep it somewhere that is neither daniel-box's disk nor the R2 bucket the snapshot is
in — putting the token next to the snapshot restores exactly the exposure the encryption removed.

Snapshots taken **before** 2026-08-20 predate the change and restore without any of this.

Rebuilding from the repo is the other recovery path. **It is the wrong one for a dead daniel-box
while daniel-server survives.** Restore the snapshot first there, because it holds the Longhorn
objects that name every volume copy on daniel-server's disk. A cluster built from the repo knows
none of those copies, so its volumes would come from backups up to a week old, or from none.
[daniel-box is dead, daniel-server survives](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives)
has the order: restore the snapshot, rejoin daniel-server, read its replicas, and use a backup only
for a volume with no usable copy. Nobody has rehearsed that order on the real servers.

When no volume copy survives, the repo is usually the better path, because
the repo is the source of truth. `hosts/bootstrap-host.sh` installs the host package and k3s,
then Flux applies every workload ([Bootstrapping Flux on a rebuilt
cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster)). The snapshot matters
for what that path does *not* reproduce: objects that exist live but are not declared, and
anything created outside the repo.

## Where the snapshots are

- Local, k3s's own schedule: `/var/lib/rancher/k3s/server/db/snapshots/`, 00:00 and 12:00.
  Each one is compressed and named `offbox-*`, and 28 are kept. The flags are the
  `etcd-snapshot-*` keys of `k3s_server_config` in `hosts/components/k3s-server/component.yml`.
- Off-box, on R2 at `s3://<r2_bucket>/etcd-snapshots/`. k3s's own schedule uploads each 00:00
  and 12:00 snapshot. It reads every S3 value from the `k3s-etcd-snapshot-s3-config` Secret in
  `kube-system`, which the `longhorn-backup` role renders. To disarm the upload, set `etcd-s3:
  false` in `k3s_server_config`. Each is named `offbox-<node>-<unix-timestamp>.zip`. It is
  compressed, and the extension is literally `.zip`. The name matters: it is what
  `--cluster-reset-restore-path` takes, and it takes it as a NAME, never a path (see below).
- Credentials for a restore: `/etc/rancher/k3s/etcd-s3.env` on daniel-box (0600 root), a package link to the file `homelab-secrets` renders
  from the `r2_*` SOPS secrets. `hosts/components/k3s-host-checks/component.yml` declares it.
  The Secret cannot serve a restore, because a restore runs when the API may be gone.

<!-- Generated from etcd-snapshot-retention in the k3s-server component; edit that. -->
--8<-- "assets/generated/fragments/etcd-offbox-retention.md"

Native retention counts every S3 entry under the `offbox-daniel-box` name prefix, including the
objects the retired 02:45 UTC upload cron wrote, and it prunes the oldest first. A read of
production on 2026-11-13 showed this. Before the 00:00 UTC native snapshot, the bucket held 28 S3 entries,
the oldest being the 2026-10-25 02:45 script object. After it, the bucket again held 28: that
object was gone, and the oldest entry was the 2026-10-26 02:45 script object. The eleven script
objects left age out as native snapshots push them off the end. The last one (2026-11-05 02:45)
sits behind the 2026-11-05 00:00 native entry, so it goes after twelve more native snapshots,
about 2026-11-19 00:00 UTC. No operator `k3s etcd-snapshot delete` is needed for them.

Check 12 of `longhorn-backup-health` watches the upload. It reports DOWN when the newest ready S3
snapshot is older than the schedule's period plus two hours (14 hours), when none exists, or
when the drop-in's `etcd-s3` is false, missing or unreadable.

The `CheckFailed` and `CheckNotReporting` alerts for `etcd-snapshot-offbox` (read from the
node_exporter textfile verdict of `etcd-token-drift.sh`, the daily token comparison) plus the
`etcd-snapshot-offbox` Healthchecks.io check cover that comparison. They keep the name of the
retired upload cron, so no rule or dead-man changed name.
The Healthchecks ping is sent from the first run regardless — but it is discarded until the check
is created by hand in the console, because the slug is sent bare and never with `?create=1`. See
`healthchecks-io-deadman.md` for its schedule and grace.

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
gives this error (measured 2026-11-04 on daniel-box, with a scratch data-dir and a closed port):

```text
level=fatal msg="Error: failed to get CA certs: Get \"https://127.0.0.1:1/cacerts\": dial tcp 127.0.0.1:1: connect: connection refused"
```

To list with no k3s server, send R2 a SigV4 `ListObjectsV2` request. The monthly drill guest has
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
`--cluster-reset-restore-path` takes. The credentials reach curl on stdin, so no key goes on the
command line.

The operator ran this block as root on daniel-box on 2026-11-05 with k3s running. It printed bare
names with the newest last. The drill guest's script sends the same request to R2.

The error quoted above the block was measured with a scratch data-dir and a closed port.
[#7106](https://github.com/DanielH2018/server/issues/7106) tracks reading it against port 6443 at
the next scheduled k3s outage.

## The gates — before stopping k3s

Three conditions decide whether the snapshot you are about to restore is a backup at all. Two
are recorded on daniel-box by crons rather than checked by hand; the third is the cluster's own
record of the snapshot you name. They run as one script, in order, and the exit code names the
first gate that refused (the shape `docs/recovery/upgrades/k3s-upgrade.md` set):

```bash
uv run python scripts/deploy_tools/runbook_gates.py etcd-restore <snapshot-name>
```

The snapshot name is the one from *Listing what is available* above — the same value
`--cluster-reset-restore-path` takes below, so the gates grade the snapshot you actually
restore. Exit 0 means all three passed; exit 1, 2 or 3 is the gate that failed and the script
prints what it found; exit 69 means gate 3 could not ask the cluster, which is not a verdict on
the snapshot (see the note under gate 3). Run it on daniel-box, before `systemctl stop k3s` —
gate 3 needs the API server up.

1. **The off-box listing leg is proven.** The weekly `--list-only` drill's stamp
   (`/var/lib/etcd-restore-drill/last-success-list-only`) must say `mode=list-only` and be
   younger than eight days — the credentials, bucket and folder worked, and the listing
   returned real snapshots. A stale stamp means the drill has been failing; find out why
   before trusting the bucket.
2. **The cluster token has an off-box baseline.** `/var/lib/homelab/etcd-token.sha256` must
   exist — see *Baseline the drift stamp when you take the copy* above. The stamp is root-only,
   so the gate checks that it exists; whether the live token still matches it is the daily
   cron's verdict, in `CheckFailed` for `etcd-snapshot-offbox`. A missing stamp means no baseline was
   ever taken, and every snapshot since 2026-08-20 is undecryptable without that copy.
3. **The snapshot you named exists and the cluster calls it restorable.** k3s records every
   local and S3 snapshot as an `ETCDSnapshotFile`; the gate matches `spec.snapshotName` against
   the name you passed and refuses anything whose `status.readyToUse` is not `true`. It also
   refuses a name containing `/` before it asks the cluster: `--cluster-reset-restore-path`
   takes a NAME, so a path there names no snapshot and k3s says so only after it has been
   stopped. An unknown name is reported with the snapshots the cluster does record, which
   separates a typo from a bucket k3s has not reconciled into CRs. The commands under *Listing
   what is available*, run as root, read the bucket itself. The read needs `k3s.cattle.io` in
   `k3s_readonly_crd_api_groups`; without it the gate exits 69 on a Forbidden.

   **This gate is drilled weekly, unlike gates 1 and 2.** Since 2026-09-24 the `--list-only`
   drill on daniel-box runs `runbook_gates.py etcd-restore --gate 3` against the snapshot it just
   listed, and treats any non-zero exit — 69 included — as a drill failure. So a k3s
   change to the `ETCDSnapshotFile` CR, or a loss of the read-only ServiceAccount's access to
   it, fires `CheckFailed` within about a week rather than waiting for the day you
   read this page. The drill cannot run gates 1 and 2: gate 1 reads the stamp that drill
   writes, and gate 2's stamp is taken by hand.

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

A local restore passes the bare name too, the one gate 3 checks. k3s changes directory to
`/var/lib/rancher/k3s/server` before it stats the value, so hard-link the snapshot there first.
k3s v1.36 also joined the value onto `db/snapshots` to decompress a `.zip`. An absolute path
then doubled, and the bare name with the link satisfies both reads. This is the form
`scripts/backup/etcd_restore_drill.sh` restores with:

```bash
sudo -i
K3S_TOKEN="$(cat /var/lib/rancher/k3s/server/token)"
export K3S_TOKEN
cd /var/lib/rancher/k3s/server
ln db/snapshots/<local-snapshot-name> <local-snapshot-name>
k3s server \
  --cluster-reset \
  --cluster-reset-restore-path=<local-snapshot-name> \
  --etcd-s3=false
rm <local-snapshot-name>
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

**daniel-pi5 is an agent too.** Run the same three commands on it. If it does not rejoin, check the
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
   before you delete it. Restore from the Longhorn backup only when no usable copy is left, and
   *after* the PVC object exists, not before.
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
