# livesync — CouchDB for Obsidian LiveSync

CouchDB backend (`k8s/roles/livesync/templates/config/local.ini.j2`) for the Obsidian
Self-hosted LiveSync plugin.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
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
  LiveSync client uses basic auth and can't pass Authelia 2FA. Each device also sends the header
  `X-Sync-Token` with the value of `livesync_sync_token`
  (`k8s/roles/traefik/templates/config/livesync-gate.yml.j2`). A sync request without it gets 404
  from Traefik and never reaches CouchDB. A 401 comes from CouchDB and means the password.
- **Depends on:** traefik
- Flux applies this tag only after the traefik Kustomization is Ready. The Deployment is
  `Recreate`, so a change that rolls it takes sync down briefly.
- **The reason is the revert, not the snapshot:** reverting the volume puts CouchDB behind what the
  devices already synced, which can start a conflict storm
  (`k8s/roles/livesync/defaults/main.yml:k8s_autodeploy_reason`).
- **A failed revision that changes livesync holds, and a volume revert is not the default answer
  here.** Reverting the B-tree desynchronises it from the clients' already-synced revisions, the
  conflict storm above. Weigh a forward fix before the revert runbook in
  `docs/recovery/drills/volume-snapshot-drills.md`.
- **`livesync-data` is on the weekly B2 tier, shard 0 (Sunday).**
  The shard is its `weekly_backup_claims` entry in `k8s/services.yml`. longhorn-reconcile
  moves a volume into a shard only from the daily group, so the claim had to be on `longhorn`
  before it uploaded anything. LiveSync's end-to-end encryption
  leaves only ciphertext in CouchDB, so the B2 copy leaks nothing. The decrypted mirror on
  the `vault-mcp` claims stays unbacked. That reason is about reverting the volume
  under live clients. A restore from B2 after a total loss can run while devices hold newer
  notes: `docs/recovery/longhorn-disaster-recovery.md`, *After the restore, by hand*, has the
  steps.
- **The claim's StorageClass is immutable once bound.** The claim moved from `longhorn-nobackup`
  to `longhorn` by the operator runbook *Moving `livesync-data` onto the weekly tier* in
  `docs/adr/background/longhorn-backup-tiering.md`, which suspends Flux on the role while the
  claim is recreated. Changing the class again means recreating the claim the same way, because
  a Flux apply of a new class to the bound claim fails as immutable and writes the stateful hold.
- **Its routes.** The builder lists
  `ingressroute.yaml` in `OMITTED_DEFAULTS`, so the published render holds no
  IngressRoute, and traefik's file-provider gate is the only router for the livesync names.

## Notable

- `templates/config/local.ini.j2` sets `require_valid_user` and LiveSync's recommended request
  and document size limits. It sets no smoosh ratio: CouchDB's default, 2.0, is what compacts
  the `.couch` bloat of Obsidian LiveSync's MVCC revisions. Admin creds are SOPS secrets.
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
- **The pod reaches DNS and no other address**, through the `livesync-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_an_app_without_the_internet_has_no_address_rule`).
  CouchDB opens no connection of its own here: each client drives its own replication. A
  server-side `_replicator` job needs a rule for its target in the policy
  (`scripts/renderer/builders/edge.py:egress`).
- **Smoosh and `_compact` reclaim only MVCC revision bloat, not live chunk growth.** Compare
  `sizes.file` with `sizes.active` in the database info document (`GET /<db>`): compaction helps
  only when `sizes.file` is well above `sizes.active`. When the two are close, the growth is
  LiveSync's live content-addressed chunks, which the plugin's own history still references. The
  lever for those is client-side, the plugin's chunk garbage collection or "Rebuild everything".

## Editing

- CouchDB cfg: `templates/config/local.ini.j2` (rendered into the k8s ConfigMap by `k8s/roles/livesync/`)
