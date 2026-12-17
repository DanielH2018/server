# bazarr — subtitle manager for the *arr stack

Bazarr pulls subtitles for the media Sonarr/Radarr manage. See repo-root `CLAUDE.md` for
shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=bazarr` gates the rollout
- **Images:** `ghcr.io/danielh2018/bazarr` (`bazarr_k8s_image`), `python`
  (`bazarr_k8s_providers_check_image`)
- **Route:** `bazarr.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** `bazarr-config` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local))
<!-- /generated_from -->

- **Port:** 6767.
- **Storage:** `bazarr-config` PVC (`longhorn`, 1Gi) holds the database and subtitle paths.
  Also mounts the shared `media-data` claim (read/write, via subPath) for the files
  themselves.
- **Flux applies it.** Its `containers_list` entry is
  in `k8s/services.yml`, so nothing applies it by hand, and a merged change reaches the cluster when
  `promote` publishes and verifies the next bundle. A Renovate automerge of its image bump runs no
  `land.sh`, so `promote`'s verify is its only gate. authelia, media-volume and traefik are flux-owned too,
  so the Kustomization lists them in `dependsOn`, and Flux applies this tag only after their
  Kustomizations are Ready. The Deployment is `Recreate`, so a change that rolls it takes the
  service down briefly.
- **The `bazarr-snapshot` Job snapshots `bazarr-config` before each revision applies**.
  The bazarr Kustomization depends on `bazarr-snapshot`, so a revision applies only
  after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the Job's checks. A failed
  revision that changes bazarr writes the stateful hold, and `promote` does not reset `prod`,
  because the failed image may already have migrated the database. Nothing reverts the claim
  on its own: the operator follows the revert runbook in `docs/recovery/drills/volume-snapshot-drills.md`.
  `k8s_autodeploy: true` still lets Renovate automerge the image bump, which is safe because a
  bad swap can be reverted to the snapshot.
- **`media-data` is neither snapshotted nor reverted** (`k8s_autodeploy_unreverted_claims`). It
  is a shared claim other roles also write; a revert can forget a subtitle file bazarr already
  wrote there, which is self-healing because bazarr checks existence before re-downloading.
- **Its snapshot and rollout.** The `bazarr-snapshot` Job takes the pre-apply snapshot. The
  Kustomization's `wait` holds the rollout.

## Notable

- `-lsNN` linuxserver tagging hides a breaking bump as a routine patch bump — the reason the
  `k8s/roles/bazarr/defaults/main.yml:k8s_autodeploy_reason` calls this out explicitly even
  after promotion.
- `k8s/roles/bazarr/builder.py:manifests` writes a fence that admits monitor-bridge to
  bazarr's API port on top of the netpol-baseline default set (traefik, prometheus, the two
  cni0 gateways) — without it monitor-bridge's health check gets refused. The caller list is
  `netpol_from` on bazarr's `containers_list` entry, rendered through
  `scripts/renderer/builders/edge.py:networkpolicy`
  (`scripts/renderer/template_filters/homepage_tiles.py:netpol_callers`).
- **Bazarr answers 400 to a Host header outside its allowed hosts list.** The list is
  `general.allowed_hosts`, set in the UI under Settings → Application → General → Host and
  stored on the `bazarr-config` PVC. Bazarr reads it from its config file alone, so no env var
  can carry it and nothing in this role sets it. It must hold the route's host: the entry's `hostname`
  (`bazarr`), then `.local.`, then the `domain` of `estate/vars.yml`, so
  `bazarr` followed by `.local.<domain>` with the domain filled in. It must also hold
  `bazarr.homelab.svc.cluster.local` (monitor-bridge and `bazarr-providers-check` dial
  it) and `localhost`. The probes send `localhost` through
  `scripts/renderer/builders/servarr.py:PROBE_HOST_HEADER`. Bazarr does not admit it on its own,
  so without that entry the liveness probe restarts the pod in a loop. An empty list turns the
  check off, and `BazarrHealthDegraded` then fires.
- **The root filesystem is read-only, and the image sets abc's uid.** On a read-only root the
  LSIO init skips the `usermod` that applies `PUID`. The media folders on `media-data` are mode
  2755 and owned by the estate uid, so bazarr must run as that uid to write subtitles beside
  them. `k8s/roles/bazarr/templates/Dockerfile.j2` therefore sets abc's uid and gid from the
  estate's `puid` and `pgid` at build time, as code-server's and home-assistant's images do.
  Changing either in the estate takes an image rebuild, which a content-tag change triggers.
  `/run` is a Memory emptyDir and `/tmp` a disk emptyDir; any other path bazarr writes outside
  `/config` and the media mount needs its own emptyDir.
  `tests/services/apps/test_arr_apps_run_read_only.py` holds both halves. The LSIO base pin
  lives in the Dockerfile's `FROM`, so a base bump is a Renovate PR on that file.

## Subtitle providers — PVC state, checked daily against a list in the defaults

**Nothing in this role configures providers.** Bazarr keeps the selection in its own database
on the `bazarr-config` PVC, so a grep of the tree proves nothing about the live set. The
`bazarr-providers-check` CronJob (`k8s/roles/bazarr/builder.py:providers_check_cronjob`, 06:47 UTC) runs
`files/providers_check.py`. It reads `general.enabled_providers` from `GET /api/system/settings`,
compares it with `bazarr_k8s_subtitle_providers` in `defaults/main.yml`, and logs one
`bazarr-providers-check: <verdict>` line. Read it with
`uv run python scripts/diagnostics/probe.py loki-query '{container="bazarr-providers-check"}' --since 48h`.
Drift exits 0 and pages nobody; an unreachable API or a rejected key leaves the Job Failed.
`flux_cronjob_gates` names the CronJob, so Flux runs a copy as a verify gate once bazarr is Ready,
and a failed copy holds the revision. The check never writes to Bazarr. After a deliberate change in the UI, edit the list in the defaults.
The API key reaches the pod as a whole `X-API-KEY: <key>` header
(`k8s/roles/bazarr/builder.py:providers_check_secret` says why it is not the bare key). The check covers
providers only, not the language profile or `minimum_score`.

The table below is the reading from the day the check was added.

Read from the live API on **2026-09-10** (`GET /api/system/settings` -> `general.enabled_providers`,
cross-checked against `GET /api/providers`, authed with the SOPS `bazarr_api_key`):

| Provider | Status |
|---|---|
| `opensubtitlescom` | Good (account `danielh2018`) |
| `gestdown` (renamed `subvault` by Bazarr 1.6.3) | Good |
| `supersubtitles` | Good |

One language profile, `English`, with no cutoff and no forced/HI variants.

**jimaku.cc is Japanese-only.** It was enabled once to find English anime subtitles and
reverted, so do not recommend it for English. `minimum_score` drops a subtitle whose release
does not match the file. When an anime episode has no English subtitle, grab a release with
English softsubs, which configarr's custom formats prefer
(`k8s/roles/configarr/CLAUDE.md`), rather than lowering the score.

To re-read it, query the pod directly rather than through Traefik — the route is behind
Authelia and an API key does not satisfy that middleware:

```bash
curl -sS -H "Host: localhost" -H "X-API-KEY: <bazarr_api_key>" http://<pod-ip>:6767/api/providers
```

### Whisper: not added, and the number that decides it

**Not adopted.** The Whisper provider transcribes the audio track when no published subtitle
exists, which is the anime and foreign-audio case the other three miss — but there is no such
case outstanding here. `GET /api/episodes/wanted` and `GET /api/movies/wanted` both returned
`"total": 0` on 2026-09-10: the three providers satisfy the only language profile with nothing
missing. Against that, Whisper needs an ASR sidecar (`whisperai.endpoint` is already stubbed at
`http://whisper:9001` in Bazarr's own defaults, pointing at nothing) and a CPU budget on
`daniel-box` (`k8s/vars.yml:k8s_primary_node`), which is also the node running
the GPU transcoder and most other workloads. So
the cost is real and the benefit was zero on 2026-09-10. **Revisit when a wanted count stays
non-zero** — that is the measurement that would change the answer, not a judgement about the
library.

## Editing

- Manifests: `k8s/roles/bazarr/builder.py`. The Service and the IngressRoute come from
  `scripts/renderer/builders/edge.py:default_service` and
  `scripts/renderer/builders/edge.py:default_ingressroutes` —
  the route's hostname, port, Authelia gate and public opt-out are the `containers_list`
  entry's.
- **The route is LAN-only.** The entry in `k8s/services.yml` sets `public_route: false`,
  so no public name renders whatever `k8s_public_route` says. The operator ruled it:
  WireGuard covers remote use.
