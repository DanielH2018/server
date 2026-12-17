# livesync — CouchDB for Obsidian LiveSync

CouchDB backend (`k8s/roles/livesync/templates/config/local.ini.j2`) for the Obsidian
Self-hosted LiveSync plugin. See repo-root `CLAUDE.md`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=livesync` gates the rollout
- **Image:** `couchdb` (`livesync_k8s_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `livesync-data` (weekly -> B2 (default target))
<!-- /generated_from -->

- **Host: daniel-box (k8s).** `local.ini.j2` lives in this role's `templates/`, rendered into
  the ConfigMap.
  Edit CouchDB config HERE, then merge; `promote` applies it.
- **Port:** 5984
- **No Authelia because** CouchDB enforces its own auth (`require_valid_user = true`); the
  LiveSync client uses basic auth and can't pass Authelia 2FA
- **Depends on:** traefik
- **Flux applies it.** Its `containers_list` entry is
  in `k8s/services.yml`, so nothing applies it by hand, and a merged change reaches the cluster when
  `promote` publishes and verifies the next bundle. traefik is flux-owned too, so the
  Kustomization lists it in `dependsOn`, and Flux applies this tag only after its Kustomization is
  Ready. The Deployment is `Recreate`, so a change that rolls it takes sync down briefly.
- **`k8s_autodeploy: false` still stops Renovate automerging the image bump.** The flag
  gates no apply: Flux applies every merged change. The denial reason above is about the
  revert, not the snapshot.
- **The `livesync-snapshot` Job snapshots `livesync-data` before each revision applies**.
  The livesync Kustomization depends on `livesync-snapshot`, so a revision applies
  only after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the Job's checks. The
  snapshot is Longhorn-local; the weekly B2 backup below is the off-site copy. A
  failed revision that changes livesync writes the stateful hold, and `promote` does not reset
  `prod`. A volume revert is not the default answer to that hold here: reverting the B-tree
  desynchronises it from the clients' already-synced revisions, which is the denial reason
  above. Weigh a forward fix before the revert runbook in `docs/recovery/drills/volume-snapshot-drills.md`.
- **`livesync-data` is on the weekly B2 tier, shard 0 (Sunday).**
  The shard is its `weekly_backup_claims` entry in `k8s/services.yml`. longhorn-reconcile
  moves a volume into a shard only from the daily group, so the claim had to be on `longhorn`
  before it uploaded anything. LiveSync's end-to-end encryption
  leaves only ciphertext in CouchDB, so the B2 copy leaks nothing. The decrypted mirror on
  the `vault-mcp` claims stays unbacked. The DENIED stance above is about reverting the volume
  under live clients. A restore from B2 runs only once every device has lost its copy, so no
  client holds a newer revision to replay, and it desynchronises nothing.
- **The claim's StorageClass is immutable once bound.** The claim moved from `longhorn-nobackup`
  to `longhorn` by the operator runbook *Moving `livesync-data` onto the weekly tier* in
  `docs/adr/background/longhorn-backup-tiering.md`, which suspends Flux on the role while the
  claim is recreated. Changing the class again means recreating the claim the same way, because
  a Flux apply of a new class to the bound claim fails as immutable and writes the stateful hold.
- **The CouchDB credentials Secret substitutes from `homelab-cluster-vars`.**
  `livesync_db_password` is a `${<key>}` placeholder in the published render. Flux substitutes
  the value from the `homelab-cluster-vars` Secret, which it decrypts from
  `secrets/cluster-vars.sops.env`. The Kustomization depends on `cluster-vars`, so a
  rotated value is live before livesync reconciles. A rotation reaches the cluster only through
  `cluster_vars.py write`, which the operator runs after a hand rotation and the rotation cron
  runs after it rotates an `auto`-tier key. The renderer stamps a restart checksum on the
  Deployment, so a changed value or a `local.ini` edit rolls the pod.
- **Its snapshot, rollout and routes.** The `livesync-snapshot` Job takes the pre-apply
  snapshot, and the Kustomization's `wait` holds the rollout. The renderer reads the role's
  `manifests_exclude_files: [ingressroute.yaml]`, so the published render holds no
  IngressRoute, and traefik's file-provider gate is the only router for the livesync names.

## Notable

- `templates/config/local.ini.j2` sets `require_valid_user`, LiveSync's recommended request
  and document size limits, and smoosh auto-compaction ratios (curbing `.couch` bloat from
  Obsidian LiveSync's MVCC revisions). Admin creds come from `secrets/secrets.yml`.
- **A setting written through Fauxton or the LiveSync setup wizard is lost on the next start.**
  The init container rebuilds `local.d/` from `local.ini` alone, so a CouchDB setting the
  clients need belongs in the template.
- **Both containers run on a read-only root filesystem.** CouchDB writes only to
  `/opt/couchdb/data`, which is the claim, and to `local.d/`, which is an emptyDir. It logs to
  stderr, and the image's `vm.args` sets no `-name`, so the node is `nonode@nohost` and writes
  no Erlang cookie. The entrypoint runs as root under `set -e`, and it `chown`s and `chmod`s
  everything under `/opt/couchdb` that is not `couchdb:couchdb` with modes 0755/0644. The
  `couchdb:3.5.3` image ships every file that way, so those passes touch only the mounts. An
  image bump that ships one root-owned or off-mode file under `/opt/couchdb` makes the pass
  fail on the read-only root, and the container exits with nothing logged. When that happens,
  revert the image bump; the claim is untouched, so a volume revert is never the answer.
- **Smoosh and `_compact` reclaim only MVCC revision bloat, not live chunk growth.** Compare
  `sizes.file` with `sizes.active` in the database info document (`GET /<db>`): compaction helps
  only when `sizes.file` is well above `sizes.active`. When the two are close, the growth is
  LiveSync's live content-addressed chunks, which the plugin's own history still references. The
  lever for those is client-side, the plugin's chunk garbage collection or "Rebuild everything".

## Editing

- CouchDB cfg: `templates/config/local.ini.j2` (rendered into the k8s ConfigMap by `k8s/roles/livesync/`)
