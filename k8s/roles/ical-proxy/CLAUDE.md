# ical-proxy — iCal feed aggregation proxy

Small Flask app (`k8s/roles/ical-proxy/files/ical_proxy.py`) that republishes several ICS
calendars, one feed each, for the Homepage calendar widget.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=ical-proxy` gates the rollout
- **Image:** `ghcr.io/danielh2018/ical-proxy` (built here)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Flux's render pulls `ghcr.io/danielh2018/ical-proxy:<content tag>`**, with
  `imagePullPolicy: IfNotPresent`, and the *Image* line above names that repository.
  The image is built from `templates/Dockerfile.j2` and holds the base and the Python packages
  alone. The Flask app, `files/ical_proxy.py`, reaches the pod as the `ical-proxy-script`
  ConfigMap mounted at `/app`
  (`k8s/roles/ical-proxy/builder.py:script_configmap`). A new pip package goes in the Dockerfile
  and in the builder's `image_packages`.
- **Host:** daniel-server, by the preferred node affinity in `k8s/roles/ical-proxy/builder.py:deployment`
- **No Traefik route** (`k8s/roles/ical-proxy/builder.py:DECIDED: no Traefik route`).
  The feeds are private and unauthenticated, and Homepage and the blackbox probe read the
  Service in-cluster, where the NetworkPolicy names each caller.
- The Deployment is `RollingUpdate` with one replica. The default surge starts the new pod before
  the old one stops, so a roll keeps one pod serving.
- **`promote` builds the image, not `k8s/image-builder`.** The renderer writes the build
  context to `DIR/images/ical-proxy/` and its content tag to `DIR/images/tags.json`, and the
  Deployment's ref reads the same tag. promote's `images` job builds each image no
  signed bundle records and pushes it to GHCR (`scripts/deploy_tools/ci_images.py`). So a merged
  edit to `templates/Dockerfile.j2`, a Renovate bump of the `FROM` digest among them, moves the
  content tag, and the next promotion builds the image and rolls the pod. An edit to
  `files/ical_proxy.py` builds nothing: it moves the restart checksum, which rolls the pod.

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
- **The Obsidian tasks come from a gist** that a plugin in the Obsidian app writes from each device.
  `calendar_4` is the gist's address. When Homepage shows old tasks and `/health` answers 200, the
  plugin on the device has stopped: open Obsidian there.
- To change the app or the image, edit `files/ical_proxy.py` or `templates/Dockerfile.j2` and
  merge. The next promotion rolls the pod, and builds an image only for the Dockerfile.

## Editing

- App: `k8s/roles/ical-proxy/files/ical_proxy.py` (tests in `k8s/roles/ical-proxy/tests/test_app.py`)
  · Image: `k8s/roles/ical-proxy/templates/Dockerfile.j2`
