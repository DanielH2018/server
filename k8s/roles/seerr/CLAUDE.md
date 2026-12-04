# seerr — media requests for Jellyfin users, sent on to Sonarr and Radarr

Seerr lets a Jellyfin user request a movie or a season. Seerr adds the movie to Radarr or the
series to Sonarr, and reads Jellyfin's library to show each request's state. See repo-root
`CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=seerr` gates the rollout
- **Image:** `ghcr.io/seerr-team/seerr` (`seerr_k8s_image`)
- **Route:** `seerr.<domain>` · `seerr.local.<domain>`, Authelia two_factor
- **Claim:** `seerr-config` (weekly -> B2 (default target))
<!-- /generated_from -->

- **The route sits behind Authelia two_factor**, by the operator's ruling on 2026-12-02.
  Every requester needs an Authelia account with a second factor, then logs into Seerr with
  their Jellyfin account. Seerr's docs name no OIDC support, so the two logins stay separate.
- **The pod prefers daniel-server.** daniel-box ran at 92% memory on 2026-12-02, and Seerr
  mounts no `media-data`, so nothing pins it to daniel-box.
- **`seerr-config` holds all of Seerr's state**: `settings.json`, which holds the Jellyfin,
  Sonarr and Radarr connections with their API keys, and `db.sqlite3`, which holds users and
  requests. The `seerr-snapshot` Job snapshots the claim before each revision applies.

## Notable

- **The role ships no Secret.** Seerr reads its connections from `settings.json` on the
  claim, which its setup wizard writes. The one key Seerr reads from the environment is its own
  `API_KEY`. A Secret holding the Sonarr, Radarr and Jellyfin keys would have no reader.
- **The setup wizard takes the in-cluster URLs**: `http://jellyfin:8096`,
  `http://sonarr:8989` and `http://radarr:7878`. A public Sonarr or Radarr hostname sends
  Seerr's API calls into Authelia's forward-auth, which answers 302. Sonarr's and Radarr's
  NetworkPolicies admit `app: seerr` through `netpol_from` on their entries in
  `k8s/services.yml`. Jellyfin's `:8096` admits every source
  (`k8s/roles/netpol-baseline/templates/networkpolicy-jellyfin.yaml.j2`).
- **Seerr renders its own fence** (`templates/networkpolicy.yaml.j2`), which admits Traefik and
  maintainerr, Seerr's one in-cluster caller. Maintainerr reads requests for its rules and
  clears the request of each title it deletes. The entry sets `netpol_role_owned: true`, so
  netpol-baseline renders no second copy.
- **Seerr adds a series with Sonarr's V3 `POST /api/v3/series`, and Sonarr runs the v5
  beta.** A source read of Sonarr's `develop` branch on 2026-12-03 found that the V3
  `AddSeries` handler still binds every field Seerr sends. `languageProfileId` is a
  getter-only `=> 1` there, so Sonarr ignores the value Seerr sends rather than rejecting it.
  The read was of `develop`, not of the pinned build, so after the wizard make one test
  request and confirm the series appears in Sonarr.
- **The root filesystem stays writable**, as in upstream's Helm chart. Next.js writes its cache
  under `/app/.next`, and nobody has run Seerr on a read-only root.
- **The probes read `/api/v1/settings/public`**, the path upstream's Helm chart probes. It
  answers before the setup wizard has run.

## Editing

- Manifests: `templates/`. The NetworkPolicy's callers are `netpol_from:` on the entry. The Service and the IngressRoute render from `k8s/templates/service-default.yaml.j2` and `k8s/templates/ingressroute-default.yaml.j2`, off the containers_list entry.
- Image pin, Renovate stance, resources, uid and the claim: `defaults/main.yml`.
