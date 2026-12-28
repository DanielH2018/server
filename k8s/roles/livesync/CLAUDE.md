# livesync — CouchDB for Obsidian LiveSync

CouchDB backend (`k8s/roles/livesync/templates/config/local.ini.j2`) for the Obsidian
Self-hosted LiveSync plugin. See repo-root `CLAUDE.md`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=livesync` gates the rollout
- **Image:** `couchdb` (`livesync_k8s_image`)
- **Route:** `livesync.<domain>` · `livesync.local.<domain>` (no browser page), no Authelia
- **Claim:** `livesync-data` (weekly -> B2 (default target))
<!-- /generated_from -->

- **The pod prefers daniel-server.** `local.ini.j2` lives in this role's `templates/`, rendered into
  the ConfigMap.
  Edit CouchDB config HERE, then merge; `promote` applies it.
- **Port:** 5984
- **No Authelia because** CouchDB enforces its own auth (`require_valid_user = true`); the
  LiveSync client uses basic auth and can't pass Authelia 2FA
- **Depends on:** traefik
- Flux applies this tag only after the traefik Kustomization is Ready. The Deployment is
  `Recreate`, so a change that rolls it takes sync down briefly.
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
  under live clients. A restore from B2 after a total loss can run while devices hold newer
  notes: `docs/recovery/longhorn-disaster-recovery.md`, *After the restore, by hand*, has the
  steps.
- **The claim's StorageClass is immutable once bound.** The claim moved from `longhorn-nobackup`
  to `longhorn` by the operator runbook *Moving `livesync-data` onto the weekly tier* in
  `docs/adr/background/longhorn-backup-tiering.md`, which suspends Flux on the role while the
  claim is recreated. Changing the class again means recreating the claim the same way, because
  a Flux apply of a new class to the bound claim fails as immutable and writes the stateful hold.
- **The CouchDB credentials Secret substitutes from `homelab-cluster-vars`.**
  `livesync_db_password` is a `${<key>}` placeholder in the published render. Flux substitutes
  the value from the `homelab-cluster-vars` Secret. The Kustomization depends on
  `cluster-vars`, so a rotated value is live before livesync reconciles. The renderer stamps a
  restart checksum on the Deployment, so a changed value or a `local.ini` edit rolls the pod.
  `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, has the steps.
- **Its snapshot, rollout and routes.** The `livesync-snapshot` Job takes the pre-apply
  snapshot, and the Kustomization's `wait` holds the rollout. The builder lists
  `ingressroute.yaml` in `OMITTED_DEFAULTS`, so the published render holds no
  IngressRoute, and traefik's file-provider gate is the only router for the livesync names.

## Notable

- `templates/config/local.ini.j2` sets `require_valid_user`, LiveSync's recommended request
  and document size limits, and smoosh auto-compaction ratios (curbing `.couch` bloat from
  Obsidian LiveSync's MVCC revisions). Admin creds are SOPS secrets.
- **`local.ini.j2` fixes CouchDB's server `uuid`, and the value must not change.** Each replication
  client keys its checkpoint on it. The init container rebuilds `local.d/` on every start, so
  without a fixed value CouchDB generates a new one and every device reads the whole sync history
  again. It is an identifier, not a secret.
- **A setting written through Fauxton or the LiveSync setup wizard is lost on the next start.**
  The init container rebuilds `local.d/` from `local.ini` alone, so a CouchDB setting the
  clients need belongs in the template.
- **Both containers run on a read-only root filesystem.** CouchDB writes only to
  `/opt/couchdb/data`, which is the claim, and to `local.d/`, which is an emptyDir. It logs to
  stderr, and the image's `vm.args` sets no `-name`, so the node is `nonode@nohost` and writes
  no Erlang cookie. The entrypoint runs as root under `set -e`, and it `chown`s and `chmod`s
  everything under `/opt/couchdb` that is not `couchdb:couchdb` with modes 0755/0644, except
  the code directories (`bin`, `erts-*`, `lib`, `releases`, `share`), which the image ships
  root-owned. Every other file in the `couchdb:3.5.4` image already has that owner and mode, so
  those passes touch only the mounts. An
  image bump that ships one root-owned or off-mode file outside the code directories makes the pass
  fail on the read-only root, and the container exits with nothing logged. When that happens,
  revert the image bump; the claim is untouched, so a volume revert is never the answer.
- **The pod reaches the internet and DNS, and no private address**, through the `livesync-egress`
  policy
  (`tests/k8s/edge/test_internet_only_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`).
  CouchDB opens no connection of its own here: each client drives its own replication. A
  server-side `_replicator` job to a private address needs an entry in the policy's `to_apps`
  (`scripts/renderer/builders/edge.py:internet_only_egress`).
- **Smoosh and `_compact` reclaim only MVCC revision bloat, not live chunk growth.** Compare
  `sizes.file` with `sizes.active` in the database info document (`GET /<db>`): compaction helps
  only when `sizes.file` is well above `sizes.active`. When the two are close, the growth is
  LiveSync's live content-addressed chunks, which the plugin's own history still references. The
  lever for those is client-side, the plugin's chunk garbage collection or "Rebuild everything".

## Editing

- CouchDB cfg: `templates/config/local.ini.j2` (rendered into the k8s ConfigMap by `k8s/roles/livesync/`)
