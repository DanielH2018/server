# media-volume — the shared media library, one filesystem for seven workloads

Declares `media-data`, the volume seven media-stack roles mount. sonarr, radarr and lidarr
mount it whole at `/data` (`scripts/renderer/builders/servarr.py:deployment`), qbittorrent
mounts `torrents/` (`k8s/roles/qbittorrent/defaults/main.yml:qbittorrent_k8s_torrents_subpath`),
slskd mounts only `torrents/slskd` (`k8s/roles/slskd/defaults/main.yml:slskd_k8s_downloads_subpath`),
and they must all see **one** filesystem or *arr imports silently become copies instead of
hardlinks. jellyfin mounts `media/` read-only and, writable, its cast photos under
`artwork/jellyfin-people`. lidarr also mounts its cover art from `artwork/lidarr-mediacover`.
navidrome mounts only
`media/music`, read-only (`k8s/roles/navidrome/defaults/main.yml:navidrome_k8s_media_subpath`).
No route — infra role, no Deployment of its own.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=media-volume` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `media-data` (not Longhorn (media-local))
<!-- /generated_from -->

- The claim carries `kustomize.toolkit.fluxcd.io/prune: disabled`, so neither a revert nor a
  removal from the bundle can delete it.
- **Must run before any role that mounts `media-data`** — the seven mounters (`sonarr`,
  `qbittorrent`, `radarr`, `jellyfin`, `navidrome`, `lidarr`, `slskd`) each carry
  `depends_on: [media-volume]` on their `containers_list` entry, and every pair is pinned by
  `tests/deploy/test_k8s_toposort.py::test_documented_pairwise_ordering_survives_an_adversarial_list`.
- **Storage:** a **static local PV** (`media-local` StorageClass) at `media_volume_host_path`
  (`/srv/media`, 400Gi advisory only — no quota behind it), deliberately not a dynamic
  `local-path` PVC — see `defaults/main.yml` for the three reasons (naming, reclaim policy,
  `WaitForFirstConsumer` chicken-and-egg).
- **The host directories belong to daniel-box's package.** `/srv/media` and its `media/`,
  `torrents/` and `artwork/` subdirectories are `tmpfiles.d` lines in
  `hosts/daniel-box/tmpfiles.d/homelab-media-volume.conf.j2`, created at boot and by
  `bootstrap-host.sh`. The PV and the package both read `estate/vars.yml:media_volume_host_path`.
- **Nothing backs the library up.** No task seeds it either.

## Notable

- **Every app that mounts the library mounts this one claim.** An app on a volume of its own
  copies on import instead of hardlinking
  (`tests/k8s/rendered_properties/_volume_property_rows.py:every-app-on-the-media-tree-mounts-one-claim`).
- **A mounter that stays `Pending` means the PV's node pin is wrong**, because the claim binds
  only once a pod schedules (`WaitForFirstConsumer`).
- Directory `mode:` is deliberately unset on the host paths
  (`hosts/daniel-box/tmpfiles.d/homelab-media-volume.conf.j2`): the library keeps the modes it
  came with from daniel-server, and pinning one would flip them on every apply.
