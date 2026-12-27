# navidrome — Subsonic-compatible music server

Navidrome serves the music library at `media/music`
(`k8s/roles/navidrome/defaults/main.yml:navidrome_k8s_media_subpath`) on the shared media volume
to its web UI and to Subsonic clients.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=navidrome` gates the rollout
- **Image:** `ghcr.io/navidrome/navidrome` (`navidrome_k8s_image`)
- **Route:** `navidrome.<domain>` · `navidrome.local.<domain>`, Authelia one_factor, not on
  public /rest/
- **Claims:** `navidrome-data` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local))
<!-- /generated_from -->

- **Pinned `tag@sha256`.**
- **Host:** daniel-box, by way of the `media-data` local PV's node pin. The builder sets no
  affinity of its own (the `DECIDED:` note in `k8s/roles/navidrome/builder.py:deployment`).
- **The library** is `media-data` at `subPath: media/music`, mounted read-only at `/music`.
  daniel-box's host package creates the directory
  (`hosts/daniel-box/tmpfiles.d/homelab-media-volume.conf.j2`). Nothing backs the library up,
  like the rest of the media volume.
- **`navidrome-data`** (`navidrome_k8s_claim`), Longhorn, 2Gi — the SQLite index, sized as
  headroom rather than a measurement.
- **The artwork and transcoding caches are an emptyDir at `/cache`** (`ND_CACHEFOLDER`). They
  evict and rewrite themselves, and on the claim every rewritten block shipped in the weekly
  B2 backup. A restart empties them, and Navidrome refills them on demand.
- **The `navidrome-snapshot` Job snapshots `navidrome-data` before each revision applies**,
  so `k8s_autodeploy: true` lets Renovate automerge an image bump that migrates the
  index. A failed revision writes the stateful hold, and the operator reverts the claim
  through `docs/recovery/drills/volume-snapshot-drills.md`.
- The Kustomization lists its dependencies (authelia, traefik, media-volume) in `dependsOn`, and
  its `wait` replaces the rollout wait.

## Notable

- **The first account created in the web UI becomes the admin.** Authelia gates the UI, so
  only a signed-in user can reach that form, but create the admin right after a fresh
  `navidrome-data`.
- **`/rest/` skips Authelia on the public name only.** Subsonic clients cannot pass
  forward-auth, so `bridge_bypass_prefixes` renders a `navidrome-public-rest` route, and
  navidrome checks each request's username and token itself. Point an app at
  `navidrome.<domain>`; the `.local.` name still sends `/rest/` through Authelia. Each user
  needs a password set in navidrome for the app to log in with.
- **Never enable navidrome's reverse-proxy auth** (`ND_EXTAUTH_TRUSTEDSOURCES`,
  `ND_EXTAUTH_USERHEADER`, or their older names `ND_REVERSEPROXYWHITELIST` and
  `ND_REVERSEPROXYUSERHEADER`). Navidrome honours the user header on `/rest/` too, so on the
  unauthenticated route anyone could name any user
  (`tests/services/media/test_navidrome_parked_route.py::test_navidrome_trusts_no_user_header_while_rest_skips_authelia`).
- **A wrong password on `/rest/` answers HTTP 200.** The Subsonic protocol reports the failure
  in the body, so CrowdSec's status-based scenarios never see a failed login there. The edge
  rate limit and each user's password strength are what stand in front of it. No CrowdSec
  whitelist row covers `/rest/`: one keyed on a 2xx would also exempt those failed logins, and
  `/rest/` has no unguessable id to key on as Jellyfin's `/Videos/<GUID>/` row does. If a
  first library sync gets a phone banned, unban it as `k8s/roles/crowdsec/CLAUDE.md`
  describes before reaching for a whitelist.
- **External services are on for ListenBrainz and Deezer only.** `ND_ENABLEEXTERNALSERVICES`
  also turns on the anonymous insights collector and the Last.fm agent, so the deployment sets
  both off. Last.fm needs an API account and two secrets that this setup does not have.
- **Each user turns on scrobbling in the UI:** Personal settings, ListenBrainz, then paste the
  user token from listenbrainz.org/settings. Nothing about it is in git.
- **The pod stays under the baseline fence** (`tests/k8s/edge/test_netpol_baseline_labels.py`).
  Traefik and Prometheus are its only callers, and the baseline admits both.
- **The pod reaches the internet and DNS, and no private address**, through the
  `navidrome-egress` policy
  (`tests/k8s/edge/test_internet_only_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`).
  Everything it dials is on the internet: ListenBrainz, Deezer and the login page's background
  images. A plugin or setting that dials a private address needs an entry in the policy's
  `to_apps` (`scripts/renderer/builders/edge.py:internet_only_egress`).
- **`/metrics` is on, with no password.** `ND_PROMETHEUS_ENABLED` serves it on the UI port,
  and the `navidrome` scrape job reads it. The route keeps `/metrics` behind
  Authelia, because only `/rest/` bypasses it.
- **The route is gated on the replica count.** `k8s/roles/navidrome/builder.py:manifests`
  writes `ingressroute.yaml` only while `navidrome_k8s_replicas` is above 0. Traefik re-reads
  every IngressRoute on each config refresh and logs `no servers found for homelab/navidrome`
  whenever the EndpointSlice behind one is empty — every ~20s, forever, burying every other
  router error. Flux prunes by its inventory (`prune: true`), so a render that
  drops the route deletes the live IngressRoute at that promotion. The entry's `hostname`
  earns the route, so the render refuses a parked role whose builder does not also list it in
  `OMITTED_DEFAULTS`
  (`tests/services/media/test_navidrome_parked_route.py::test_a_parked_navidrome_that_still_earns_its_route_is_refused`).
- **`Recreate` strategy**, not rolling: the data PVC is RWO on a single Longhorn replica, and
  SQLite wants one writer. A change that rolls it takes the service down briefly.

## Parking it again

Set `navidrome_k8s_replicas: 0`, drop `k8s_autodeploy_snapshot_pvcs` and turn
`k8s_autodeploy` off (a snapshot-protected role must have a pod,
`tests/longhorn/test_volume_revert_include.py::test_every_snapshot_role_restores_its_own_replicas`),
and add `probe: false` to the `containers_list` entry so the derived ingress probe does not fire
forever (`scripts/renderer/template_filters/ingress_probes.py:ingress_probe_targets`). Drop the
entry's `metrics` item too, or the `navidrome` scrape job reads `up == 0` and pages. The route
leaves with the replica count, once `builder.py` also sets
`OMITTED_DEFAULTS = ["ingressroute.yaml"]`
(`tests/services/media/test_navidrome_parked_route.py::test_a_parked_navidrome_renders_no_route`).
