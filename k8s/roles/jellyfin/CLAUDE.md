# jellyfin — the media server, and the fleet's only GPU workload

Jellyfin, transcoding on the AMD GPU the `dri-device-plugin` role advertises. It reads the
shared `media-data` library and owns its own config volume.

This file holds the rules. `docs/services/media/jellyfin-plugins.md` holds the per-plugin record
and the decisions behind them. `k8s/roles/jellyfin/docs/jellyfin-attachment-latency.md` has why the
first play of a file with many fonts starts slowly, a cost the operator accepted.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=jellyfin` gates the rollout
- **Images:** `lscr.io/linuxserver/jellyfin` (`jellyfin_k8s_image`), `python`
  (`k8s_python_image`)
- **Route:** `jellyfin.<domain>` · `jellyfin.local.<domain>`, no Authelia
- **Claims:** `jellyfin-config` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local))
<!-- /generated_from -->

## Raise a plugin and the Jellyfin image together; the newest plugin release is routinely the wrong one

- **The image is pinned in lockstep with the `targetAbi` of both installed plugins** — ani-sync
  and Intro Skipper. **Raise a plugin and the image together,
  never one alone**, and **each addition TIGHTENS the pin**: the constraint is `max` over the declared
  `targetAbi` values. The `jellyfin-image-satisfies-every-plugin-target-abi` row of
  `tests/repo/_config_file_rows.py:CONFIG_FILE_ROWS` reads each `targetAbi` from
  `defaults/main.yml`, so it covers a plugin added without its own guard. **Ask what blocks the next Jellyfin line
  before planning a bump**; the docs page has that survey.
- **The newest plugin release is routinely the wrong one**, because **picking the wrong asset
  installs cleanly and never loads**. The docs page, *How the installers sweep and hold plugin
  versions*, has each plugin's tag scheme.
- **There is no way back to 10.11 with the library database.** The 12 image line migrated it one
  way, and no 10.11 copy is left: the snapshots that predate the move are pruned, and no B2
  backup of `jellyfin-config` predates it. A 10.11 image would need an empty claim and a full
  rescan, which loses users, watch history and plugin settings.

## `auth_exempt` leaves Jellyfin's local accounts as the only authentication; re-raising it is a decision

- **`auth_exempt` — no forward-auth middleware on a public route**, so **nothing but
  Jellyfin's own local accounts authenticates it**, because the SSO-Auth plugin is not installed.
  Removing `auth_exempt` breaks native clients, so re-raising it is a decision.

## Dropping a plugin installer is not a removal, and plugin configuration is dashboard state on the PVC

- **No Jellyfin plugin deletes media.** Maintainerr is the only thing that deletes library media
  (`k8s/roles/maintainerr/CLAUDE.md`); the operator removed Media Cleaner, which did the same
  job, on 2026-12-17. Adding a deleting plugin back is a decision.
- **Plugin configuration is dashboard state on the PVC and stays there** — it
  lives in the plugins directory under `configurations/`, and the sweep leaves a removed plugin's
  settings there. Pinning changes the version, not what it points at.
  Jellyfin's transcoding settings, its encoding.xml on the volume, are dashboard state too. The docs page,
  *Transcoding settings*, is their only copy off the volume.
- **`sweep-unlisted-plugins` removes every plugin this role does not install**, because
  **dropping an installer is not a removal**: Jellyfin scans the PVC directory every start.
  `tests/services/jellyfin/test_jellyfin_plugin_allowlist.py` holds its `KEEP` tuple equal to
  the set the installers write.
- **Each installer holds its own version on every start**, outside the `already
  installed` branch a restart takes, and `autoUpdate: false` goes into the plugin's `meta.json`.
  `tests/services/jellyfin/test_jellyfin_plugin_pins_hold_across_a_restart.py` runs both
  installers against a seeded directory.
- **Read the live plugin census from the pod's log**; the docs page says how.

## The snapshot cap is deliberately loose and derived from the PVC size; keep the pre-apply snapshot armed

The `jellyfin-snapshot-cap` Job patches `spec.snapshotMaxSize` on the volume backing `jellyfin-config`, to
`k8s/roles/jellyfin/defaults/main.yml:jellyfin_k8s_snapshot_max_size` — 2 ×
`k8s/roles/jellyfin/defaults/main.yml:jellyfin_k8s_size`, 16 GiB. Longhorn's default is `"0"`, uncapped.

- **A rebuilt volume stays uncapped until the next revision that rolls jellyfin**, because the
  patch runs after the claim applies
  (`k8s/roles/jellyfin/builder.py:DECIDED: under Flux the cap runs in`).
- **The cap is a mutation Job, `k8s/roles/jellyfin/builder.py:snapshot_cap_job`.** It resolves the volume from
  the claim's `spec.volumeName`
  (`k8s/roles/jellyfin/files/jellyfin_snapshot_cap.py:volume_name`) and patches only a differing
  cap, so a re-run writes nothing
  (`k8s/roles/jellyfin/tests/test_jellyfin_snapshot_cap.py::test_a_second_run_changes_nothing`).
  Its Role grants `get` and `patch` on every Longhorn volume, the stated trade, and
  `k8s/roles/longhorn-reconcile/builder.py:admission_policy` keeps the patch off a volume's owners.
- **Longhorn picks the number, not you.** It accepts `"0"` or a value no smaller than
  `Volume.Spec.Size` × 2, so the var stays derived: a hardcoded one goes illegal once the PVC
  passes half of it, and the webhook then refuses the patch on every deploy
  (`tests/longhorn/test_jellyfin_snapshot_max_size.py::test_the_cap_stays_legal_when_the_pvc_is_raised`).
- **A reached cap refuses, it does not prune**, and `k8s/volume-snapshot` snapshots before it
  prunes — so a cap tight enough to be hit would latch the deploy and the weekly Longhorn backup
  together, so the cap stays loose. The copy from before the last image change never expires and
  counts toward the cap; the docs page, *Why the snapshot cap is 16 GiB and deliberately loose*,
  has the way out of a full one.
- **The pre-apply snapshot stays armed.** A failed image bump can leave the library database
  unreadable by the old image, and the snapshot is the way back.

## How the workload is wired: storage, GPU, LAN address, the pre-pull and the verify Jobs

- **Persists:** `jellyfin-config` (`longhorn`, 8Gi) — the library database, artwork
  and trickplay data. `media-data` (from `k8s/media-volume`) is mounted read-only at `/data`.
- **`jellyfin-config` is backed up to B2 weekly, on Mondays.** Its `weekly_backup_claims` entry
  in `k8s/services.yml` names the shard. The operator ruled it back on 2026-12-24. A rescan
  rebuilds the library and its metadata, but users, watch history and plugin settings come back
  only from a backup or a local Longhorn snapshot. Watch B2's storage cap: the database's
  scattered writes uploaded 0.74 to 0.84 GB a week before the claim left the tier on
  2026-12-05. `media-data` is not backed up.
- **The cast photos, `/config/data/metadata/People`, are a writable `media-data` subPath**
  (`k8s/roles/jellyfin/defaults/main.yml:jellyfin_k8s_people_dir`), so they are never backed
  up. The operator ruled that re-fetchable art leaves backup. daniel-box's package creates the
  folder (`hosts/daniel-box/tmpfiles.d/homelab-media-volume.conf.j2`), because the kubelet would
  make a missing one as root. A restore of `jellyfin-config` brings back no cast photos, and
  Jellyfin downloads them again on the next metadata refresh.
- **GPU:** requests the `devic.es/dri` extended resource. `jellyfin-verify` opens the render node
  from a pod built like jellyfin's on every revision that rolls it. Its checks omit the VAAPI encode and
  the HDR tone-mapping check, which need `pods/exec` (operator ruling).
  `K8sExtendedResourceMissing` is the other hardware signal.
- **LAN address:** a MetalLB LoadBalancer Service on a fixed IP, typed into TV and phone clients
  by hand and asserted after apply — a MetalLB misconfiguration otherwise moves the Service to an
  auto-assigned address with the pod still healthy. observability's
  `JellyfinLanAddressNotPinned` rule watches the same address from kube-state-metrics, at
  `warning` with `verify="true"`, so the soak checks it on every revision. Its address is a
  literal, so moving the VIP is an edit to that rule too.
- **A person merges each image and plugin bump** (`k8s_autodeploy: false`), because the deploy
  restarts Jellyfin and ends every playback. `k8s/volume-snapshot` snapshots `jellyfin-config`
  before each deploy, and `scripts/backup/volume_revert.py` restores it. `media-data` is mounted
  but **not** covered by that revert.
- **The `jellyfin-prepull` Kustomization pulls the images before the `Recreate`**, so the old pod
  serves through a 340 MB pull from GHCR (`flux_prepull_timeout` in `defaults/main.yml`).
  The pull Job copies the pod's placement, so the pod names its node with a required affinity
  on the same `k8s_primary_node` media-data's PV pins. That pin moves no pod.
- **Each plugin init container runs its own script, `templates/config/<name>.py.j2`**, in the
  order `k8s/roles/jellyfin/builder.py:PLUGIN_INIT` lists. A script is a payload template, so its
  comments reach the pod and a pin reaches it through `defaults/main.yml`.
- **The plugin init containers run on a read-only root, and the jellyfin container does
  not.** The installers (`k8s/roles/jellyfin/builder.py:plugin_init`) write only under
  `/config` and stage inside
  `/config/data/plugins`, so they need no `emptyDir`. On a read-only root the LSIO init skips
  the `usermod` that applies `PUID`, so jellyfin would run as uid 911. Its database and the
  cast photos on `media-data` belong to uid 1000, and `init-jellyfin-config` re-owns
  `/config/data/plugins` to uid 911, which locks out the installers on the next start.
- **The pod reaches the internet and DNS, and no private address**, through the `jellyfin-egress`
  policy
  (`tests/k8s/edge/test_app_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`).
  Metadata, artwork, the plugin downloads and Ani-Sync are all on the internet. A Live TV tuner or
  a plugin that dials a LAN address therefore fails until the policy admits it
  (`scripts/renderer/builders/edge.py:egress`).
- SSDP/DLNA discovery is deliberately unsupported: MetalLB's L2 mode does not carry multicast,
  so this pod stays off `hostNetwork`.
- **`k8s/roles/jellyfin/builder.py:verify` writes jellyfin's two Jobs**, which the renderer emits into
  `jellyfin-verify`: `verify_job` runs `files/jellyfin_verify.py`, and `snapshot_cap_job` is the
  snapshot cap above, as a mutation Job. Both specs embed a digest of jellyfin's rendered
  Deployment, so every change that rolls jellyfin renames them and Flux runs them again.
  `scripts/renderer/tests/manifests/test_renderer_job_census.py::test_the_live_bundle_passes_every_row`
  runs the Job census over them.
  `docs/services/media/jellyfin-plugins.md`, *What the verify Jobs check*, has the checks and
  why the VAAPI encode and the HDR tone-mapping check have no Job form.
