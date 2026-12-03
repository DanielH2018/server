# jellyfin — the media server, and the fleet's only GPU workload

Jellyfin, transcoding on the AMD GPU the `dri-device-plugin` role advertises. It reads the
shared `media-data` library and owns its own config volume.

This file holds the rules. `docs/services/media/jellyfin-plugins.md` holds the per-plugin record — what each of the
five installed plugins is, what a move to a new Jellyfin line needs, the census of what the pod loads,
the Trakt and SSO-Auth decisions, and why the snapshot cap is the number it is.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=jellyfin` gates the rollout
- **Images:** `lscr.io/linuxserver/jellyfin` (`jellyfin_k8s_image`), `python`
  (`jellyfin_k8s_plugin_init_image`)
- **Route:** `jellyfin.<domain>` · `jellyfin.local.<domain>`, no Authelia
- **Claims:** `jellyfin-config` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local))
<!-- /generated_from -->

- **The image is pinned in lockstep with the `targetAbi` of every installed plugin** — ani-sync,
  Intro Skipper, Webhook, Merge Versions and Media Cleaner. **Raise a plugin and the image together,
  never one alone**, and **each addition TIGHTENS the pin**: the constraint is `max` over the declared
  `targetAbi` values. Do not read the floor off this sentence —
  the `jellyfin-*` rows of `tests/repo/_config_file_rows.py:CONFIG_FILE_ROWS` derive it from
  `defaults/main.yml` and covers a plugin added without its own guard. **Ask what blocks the next
  Jellyfin line before planning a bump**; the docs page has that survey.
- **`auth_exempt` — no forward-auth middleware on a public route**, so **nothing but
  Jellyfin's own local accounts authenticates it** since SSO-Auth was removed (#1674).
  Removing `auth_exempt` protects the route but breaks native clients, so re-raising it is a
  decision, not a fix.
- **Persists:** `jellyfin-config` (`longhorn`, backed up, 8Gi) — the library database, artwork
  and trickplay data. `media-data` (from `k8s/media-volume`) is mounted read-only, twice.
- **The cast photos, `/config/data/metadata/People`, are a writable `media-data` subPath**
  (`k8s/roles/jellyfin/defaults/main.yml:jellyfin_k8s_people_dir`), so they are never backed
  up. They held 245 MB of the claim's 410 MB and grow with every new show. The operator ruled on
  2026-12-03 that re-fetchable art leaves backup. The `relocate-people` init container
  (`k8s/templates/relocate-dir.yml.j2`) moves any copy still on the claim. A restore of
  `jellyfin-config` brings back no cast photos, and Jellyfin downloads them again on the next
  metadata refresh.
- **GPU:** requests the `devic.es/dri` extended resource. `jellyfin-verify` opens the render node
  from a pod built like jellyfin's on every revision that rolls it. The flip dropped the VAAPI encode and
  the HDR tone-mapping checks, which needed `pods/exec` (operator ruling on #5451). M2's
  `K8sExtendedResourceMissing` is the other hardware signal.
- **LAN address:** a MetalLB LoadBalancer Service on a fixed IP, typed into TV and phone clients
  by hand and asserted after apply — a MetalLB misconfiguration otherwise moves the Service to an
  auto-assigned address with the pod still healthy. observability's
  `JellyfinLanAddressNotPinned` rule watches the same address from kube-state-metrics, at
  `warning` with `verify="true"`, so the soak checks it on every revision. Its address is a
  literal, so moving the VIP is an edit to that rule too.

## Notable

- `k8s_autodeploy: true` lets Renovate automerge an image bump despite `Recreate` + RWO storage —
  the pre-apply Longhorn snapshot `k8s/volume-snapshot` takes on `jellyfin-config` (restorable by
  `scripts/backup/volume_revert.py`) is what makes that safe. `media-data` is mounted but **not** covered by that revert.
- **The `jellyfin-prepull` Kustomization pulls the images before the `Recreate`**, so the old pod
  serves through a 340 MB pull from GHCR (`flux_prepull_timeout` in `defaults/main.yml`, #5855).
  The pull Job copies the pod's placement, so the pod names its node with a required affinity
  on the same `k8s_primary_node` media-data's PV pins. That pin moves no pod.
- SSDP/DLNA discovery is deliberately unsupported: MetalLB's L2 mode does not carry multicast,
  so this pod stays off `hostNetwork`.
- **The newest plugin release is routinely the wrong one.** Intro Skipper tags `10.11/v…` and
  `12.0/v…` in parallel, each Webhook major targets one Jellyfin line, Merge Versions tags the
  release line by Jellyfin version, and Media Cleaner encodes the server ABI in its version's
  fourth segment — where **picking the wrong asset installs cleanly and never loads**.
- **The 12 image line migrated the database one way.** An image revert alone cannot take the
  pod back to 10.11: the rollback also restores `jellyfin-config` from the snapshot taken before
  the 12 revision. `docs/services/media/jellyfin-plugins.md`, *Moving to a new Jellyfin line*, has the steps.
- **An installer's shape follows its zip.** A zip carrying its own `meta.json` (Webhook, Media
  Cleaner) is unpacked as-is; a DLL-only zip (Intro Skipper, Merge Versions) needs the init container
  to write `meta.json`, or Jellyfin invents one from the directory name.
- **Plugin configuration is dashboard state on the PVC and stays there** — Media Cleaner's deletion
  rules (it **deletes media files** by rule) and Webhook's destination live under
  `/config/data/plugins/configurations/`. Pinning changes what version runs, not what it is pointed
  at.
- **`sweep-unlisted-plugins` removes every plugin this role does not install** (#2873), because
  **dropping an installer is not a removal** — the install wrote `<Name>_<Version>` onto the PVC and
  Jellyfin scans that directory every start. It runs before the installers, skips `configurations/`
  by name, and `tests/services/jellyfin/test_jellyfin_plugin_allowlist.py` holds its `KEEP` tuple
  equal to the set the installers write. **It matches names, not versions** by design, so a newer
  directory `Update Plugins` downloaded survives it — the next bullet removes that one.
- **Each installer holds its own version on every start** (#2905), through two steps that both sit
  OUTSIDE the `already installed` branch — the branch a restart takes. The superseded sweep removes
  every `<Name>_*` directory the pin does not name, and `autoUpdate: false` goes into the plugin's
  `meta.json`, which is what stops the fetch recurring (it defaults to TRUE). The sweep runs AFTER
  the download, so a failed install leaves the working version in place.
  `tests/services/jellyfin/test_jellyfin_plugin_pins_hold_across_a_restart.py` runs all five
  installers against a seeded directory.
- **`templates/verify/` holds jellyfin's two Jobs**, which the renderer emits into
  `jellyfin-verify`.
  - `job.yaml.j2` runs `files/jellyfin_verify.py`, which makes two checks: the render
    node opens, and the library sits at the depth
    Jellyfin's database expects, with a real file readable. Its pod is built like jellyfin's, with
    the same device request, render group, PUID and both read-only `media-data` mounts, so it
    checks that wiring and not the live pod. It dials no Service and no API, so it needs no fence
    peer and no Role.
  - The VAAPI encode and the HDR tone-mapping check have no Job form: the Job image has no
    ffmpeg, and the Job census forbids spawning a process and opening a socket. The operator
    ruled on #5451 that the flip drops both.
  - `cap.yaml.j2` is the snapshot cap below, as a mutation Job.
  - Both Jobs' specs embed a digest of jellyfin's rendered Deployment, so every change that
    rolls jellyfin renames them and Flux runs them again. `tests/test_jellyfin_verify.py`
    renders the Jobs through the Job census.
- **Read the live plugin census from the pod's log**, not from this file:
  `kubectl -n homelab logs <pod> -c jellyfin | grep 'Loaded plugin:'`. The image bundles five of its
  own, which move with `jellyfin_k8s_image` and need no pin here.

## The snapshot-space cap on `jellyfin-config`

The `jellyfin-snapshot-cap` Job patches `spec.snapshotMaxSize` on the volume backing `jellyfin-config`, to
`k8s/roles/jellyfin/defaults/main.yml:jellyfin_k8s_snapshot_max_size` — 2 ×
`k8s/roles/jellyfin/defaults/main.yml:jellyfin_k8s_size`, 16 GiB today. Longhorn's default is
`"0"`, uncapped, and this role snapshots before every deploy — so without the patch the backend grows
behind a PVC that is itself capped.

- **The patch runs after the claim applies, so a rebuilt volume stays uncapped until the next
  revision that rolls jellyfin.** The `DECIDED:` marker in
  `k8s/roles/jellyfin/templates/verify/cap.yaml.j2:DECIDED: under Flux the cap runs in` has why
  (#3387).
- **The cap is a mutation Job, `templates/verify/cap.yaml.j2`.** It runs
  `files/jellyfin_snapshot_cap.py` in `jellyfin-verify`, after the claim applies. It resolves
  the volume from the claim's `spec.volumeName`
  (`k8s/roles/jellyfin/files/jellyfin_snapshot_cap.py:volume_name`) and patches only a differing
  cap, so a re-run writes nothing
  (`k8s/roles/jellyfin/tests/test_jellyfin_snapshot_cap.py::test_a_second_run_changes_nothing`). Its Role in `longhorn-system` grants `get` and `patch` on every Longhorn
  volume, because the renderer cannot know the volume's generated name; that is the stated
  trade.
- **Longhorn picks the number, not you.** It accepts `"0"` or a value no smaller than
  `Volume.Spec.Size` × 2, so the var stays derived: a hardcoded one goes illegal the moment the PVC
  is raised past half of it, and the admission webhook then refuses the patch on every deploy
  (`tests/longhorn/test_jellyfin_snapshot_max_size.py::test_the_cap_stays_legal_when_the_pvc_is_raised`).
- **A reached cap refuses, it does not prune**, and `k8s/volume-snapshot` snapshots before it
  prunes — so a cap tight enough to be hit would latch the deploy and the weekly Longhorn backup
  together (#1560). That is why the cap is deliberately loose rather than tuned to usage; the docs
  page has the headroom measurement (`docs/services/media/jellyfin-plugins.md`).
- **The pre-apply snapshot stays armed.** `k8s_autodeploy: true` is justified *by* that snapshot in
  `k8s/roles/jellyfin/defaults/main.yml:k8s_autodeploy_reason`, so disarming it means turning Renovate's automerge off for the fleet's
  only GPU workload — a much larger trade than bounding backend growth.
