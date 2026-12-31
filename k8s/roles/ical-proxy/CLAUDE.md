# ical-proxy — iCal feed aggregation proxy

Small Flask app (`k8s/roles/ical-proxy/files/ical_proxy.py`) that republishes several ICS
calendars, one feed each, for the Homepage calendar widget. See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=ical-proxy` gates the rollout
- **Image:** `ghcr.io/danielh2018/ical-proxy` (built here)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Flux's render pulls `ghcr.io/danielh2018/ical-proxy:<content tag>`**, with
  `imagePullPolicy: IfNotPresent`, and the *Image* line above names that repository.
  The image is built from `templates/Dockerfile.j2`, with the Flask app in `files/ical_proxy.py`, shipped into the
  image as `app.py`.
- **Host:** daniel-server, by the preferred node affinity in `k8s/roles/ical-proxy/builder.py:deployment`
- **No Traefik route** (`k8s/roles/ical-proxy/builder.py:DECIDED: no Traefik route`).
  The feeds are private and unauthenticated, and Homepage and the blackbox probe read the
  Service in-cluster, where the NetworkPolicy names each caller.
- The Deployment is `RollingUpdate` with one replica. The default surge starts the new pod before
  the old one stops, so a roll keeps one pod serving.
- **`promote` builds the image, not `k8s/image-builder`.** The renderer writes the build
  context to `DIR/images/ical-proxy/` and its content tag to `DIR/images/tags.json`, and the
  Deployment's ref reads the same tag. promote's `images` job builds each image no
  signed bundle records and pushes it to GHCR (`scripts/deploy_tools/ci_images.py`). So a merged edit to
  `files/ical_proxy.py` or `templates/Dockerfile.j2` moves the content tag, and the next
  promotion builds the image and rolls the pod. A Renovate bump of the `FROM` digest moves it
  the same way.
- **The calendar-feed Secret substitutes from `homelab-cluster-vars`.** `calendar_1`,
  `calendar_2` and `calendar_4` are `${<key>}` placeholders in the published render. Flux
  substitutes the values from the `homelab-cluster-vars` Secret. The Kustomization depends on
  `cluster-vars`, so a rotated value is live before ical-proxy reconciles, and the restart
  checksum rolls the pod. `docs/deploy/secret-rotation.md`, *Rotating a value the cluster
  reads*, has the steps.
- **Its image build and rollout.** Promote's `images` job builds the image and pushes it to
  GHCR. The Kustomization's `wait` holds the Deployment's rollout, and the renderer stamps the
  restart checksum on it.
  `k8s_autodeploy: true` gates no apply: Flux applies every merged
  change. It still decides whether Renovate automerges the image bump.

## Notable

- Aggregates Google + Obsidian ICS URLs (`calendar_1/2/4` from secrets, rendered by
  `k8s/roles/ical-proxy/defaults/main.yml:render_secrets`, and the public US holidays address,
  `k8s/roles/ical-proxy/builder.py:HOLIDAYS_ICS_URL`, served at `/calendar3.ics`),
  refreshing every 15 min
  (`REFRESH_INTERVAL` in `k8s/roles/ical-proxy/builder.py:deployment`, read by
  `k8s/roles/ical-proxy/files/ical_proxy.py:refresh_loop`). Not exposed publicly — Homepage
  consumes it over the private network (`k8s/roles/ical-proxy/builder.py:manifests`).
- **A long timed event also shows on its later days.** Homepage shows a timed event on its
  first day only, so the app adds an all-day event for the later days, in US Central time, of
  one that lasts 20 hours or more (`k8s/roles/ical-proxy/files/ical_proxy.py:later_days`). A
  repeating event gets none.
- **A feed that has never loaded is retried between refreshes**, about a minute after the
  first pass and then with doubling waits, so a failed fetch at start does not leave that
  calendar empty until the next refresh (`k8s/roles/ical-proxy/files/ical_proxy.py:refresh_loop`).
- **A failed refresh keeps the last good copy, so `/calendar<n>.ics` answers 200 however
  stale it is.** `/health` answers 503, naming each stale feed, once a configured feed has gone
  `STALE_AFTER_INTERVALS` times `REFRESH_INTERVAL` without a successful refresh
  (`k8s/roles/ical-proxy/files/ical_proxy.py:stale_feeds`). The `blackbox-extra` job probes
  `/health`, so a stale feed fires `ExtraProbeFailed`.
- **An Obsidian task with no date is served as due today, all day.** Homepage otherwise puts it
  at the minute the page loads (`k8s/roles/ical-proxy/files/ical_proxy.py:process_obsidian_ics`). `TZ` in
  `k8s/roles/ical-proxy/builder.py:deployment` decides which day that is.
- To change the image, edit `templates/Dockerfile.j2` or the app and merge. The next
  promotion builds the new content tag and rolls the pod.

## Editing

- App: `k8s/roles/ical-proxy/files/ical_proxy.py` (tests in `k8s/roles/ical-proxy/tests/test_app.py`)
  · Image: `k8s/roles/ical-proxy/templates/Dockerfile.j2`
