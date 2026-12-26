# homepage — Application dashboard

The landing dashboard (gethomepage) with service tiles, widgets and bookmarks. It runs two
copies, one on daniel-server and one on daniel-pi5. See repo-root `CLAUDE.md` for shared
conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=homepage` gates the rollout
- **Images:** `ghcr.io/gethomepage/homepage` (`homepage_k8s_image`), `alpine`
  (`k8s_alpine_image`)
- **Route:** `homepage.<domain>` · `homepage.local.<domain>`, Authelia one_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Depends on:** traefik, authelia

## Edit the .j2 files, never the live config: the emptyDir is reseeded from the Secret at every pod start

All of it renders into one Secret (`k8s/roles/homepage/builder.py:config_secret`). The
`seed-config` initContainer mounts it read-only and copies it into the writable emptyDir the app
reads as `/app/config` (`k8s/roles/homepage/builder.py:deployment`):

- `templates/config/{settings,bookmarks,widgets,services,docker,kubernetes}.yaml.j2`,
  `custom.css.j2` and `custom.js.j2` — every app config file. Each stays a Jinja template,
  and the builder renders the ones `k8s/roles/homepage/builder.py:CONFIG_FILES` lists.
  `services.yaml` is the tile list; edit it here and nowhere else.
- **`custom.js` reloads a tab the operator returns to after one calendar refetch.** The
  calendar widget merges each refetch into its state and drops nothing until a reload, so a
  long-open tab shows a checked-off or rescheduled task on its old day too. Flux substitutes
  `${…}` in this Secret, so the script holds no dollar-brace. ENFORCED by
  `tests/services/homepage/test_homepage_reload_on_return.py`.
- **`custom.js` fires a `focus` event every 5 minutes, which refreshes every widget.** Eight
  tiles and the weather have no timer of their own. Keep the weather's `cache:` in
  `widgets.yaml.j2` below that interval. ENFORCED by
  `tests/services/homepage/test_homepage_refreshes_widgets.py`.
- **`custom.js` opens each link on its `.local.` name while the browser is on the LAN.** Keep
  every `href` public. The script switches a link once Jellyfin's `/health` answers on the LAN
  name, so every link stays public while Jellyfin is down. A service that works only on its
  public name goes in the script's `PUBLIC_ONLY`. Quicklaunch opens the configured `href`, so
  its links stay public. ENFORCED by
  `tests/services/homepage/test_homepage_prefers_lan_links.py`.
- **`custom.js` sends a signed-out tab to the sign-in page once.** A failed request prompts a
  probe of `/api/healthcheck`, and only Authelia's redirect or 401 to that probe counts. A
  widget's own 401 and an outage leave the page alone. ENFORCED by
  `tests/services/homepage/test_homepage_signs_in_once.py`.
- `k8s/roles/homepage/builder.py:icons_configmap` — base64s the icons
  `k8s/roles/homepage/builder.py:ICONS` lists from `files/` into a ConfigMap.

Edit the `.j2` files, never the live config: the emptyDir is reseeded from the Secret on every
pod start, so a live edit is lost at the next restart.

The container runs on a read-only root. It writes only to the `/app/config` emptyDir (its
config skeleton and `logs/homepage.log`) and the `/tmp` emptyDir. A path it starts writing
goes into `HOMEPAGE_WRITABLE_PATHS` in `tests/k8s/rendered_properties/_read_only_path_property_rows.py`.

## A config edit alone triggers these: a credential in `key:`, `ingress: false`, `homepage_widget: true`, group names

`docs/services/homepage-widgets-and-layout.md` holds the grid and stat-block derivations, the
per-widget record, and the reasons and incidents behind every rule below. Read it before you
change a `columns:` count, a tile's stats or anything in `custom.css.j2`.

- **A widget's credential goes in `key:`, never in `url:`.** `proxy.js` logs the full request
  URL on any non-2xx. ENFORCED by
  `tests/services/homepage/test_homepage_widget_urls_carry_no_credentials.py`.
- **Keep `ingress: false` in `kubernetes.yaml.j2`.** An omitted key lists every Ingress in
  the cluster on each page load, and `k8s/roles/homepage/builder.py:rbac` grants no such read. ENFORCED with the
  grant by `tests/k8s/rbac/test_k8s_manifests_rbac.py`.
- **A widget dialling a ClusterIP needs `homepage_widget: true` on the target's entry**, which
  adds homepage to the target's fence and builds the URL
  (`scripts/renderer/template_filters/homepage_tiles.py`). ENFORCED by
  `tests/services/homepage/test_homepage_tiles_filter.py`. Headlamp's and Pi-hole's
  widgets are the exceptions: they read Prometheus, whose fence names homepage itself
  (`k8s/roles/netpol-baseline/builder.py:prometheus_callers`).
- **A `layout:` key in `settings.yaml.j2` matches a group in `services.yaml.j2` by NAME.** An
  unmatched one is silently dead, so edit both files together.
- **`fields:` takes upstream's block names, and drops an unknown name silently.**
- **A tile's `href` comes from the entry's `hostname`** through `homepage_href`. The tiles
  stay hand-placed, because their order is measured layout.

## Block headings are renamed in CSS; Karma sends its own filters; Longhorn is configured across two files

- **Rename a block's heading in `custom.css.j2`, never in config.** The CSS matches tiles by
  `href` and blocks by position, so a block's index must agree with that widget's `fields:`
  order. ENFORCED by `tests/services/homepage/test_homepage_block_label_overrides.py`.
- **A filter added to Karma's `filters.default` goes into the Karma tile's requests in the
  same change.** Karma's API ignores the config's default
  (`tests/services/homepage/test_homepage_karma_tile.py::test_each_tile_request_sends_karmas_default_filters`).
- **The Longhorn widget's `url` goes in `providers.longhorn.url` in
  `templates/config/settings.yaml.j2`.** A `url:` in `widgets.yaml.j2` is ignored and the tile
  renders empty. ENFORCED by `tests/services/homepage/test_homepage_longhorn_widget_url.py`.

## Two copies: one browser stays on one copy, and neither node is required

- **Each route carries a sticky cookie.** `/api/hash` includes the pod's start time, and the page
  reloads whenever the hash changes, so a browser that alternates between the copies keeps
  reloading. ENFORCED by the `homepage-routes-keep-a-browser-on-one-copy` row of
  `tests/k8s/rendered_properties/_edge_property_rows.py`.
- **Both nodes are preferences** (`k8s/roles/homepage/builder.py:placement`). A copy starts on
  daniel-box while daniel-server or daniel-pi5 is down, so a rollout never waits for the Pi. It
  stays on daniel-box until the next rollout. ENFORCED by the `no-pod-requires-daniel-pi5` row of
  the same file.

## The tile list is curated, and the server renders `/` from the config on every load

- **The tile list is CURATED, not a census of what is routed.** Nine routed link tiles are
  deliberately absent, because the operator does not want them on the dashboard. Do not
  "restore" them by comparing `services.yaml.j2` against `containers_list`. `livesync` has no
  IngressRoute at all.
- **The pod needs no startup hook.** Homepage renders `/` from its config on every request
  (`getServerSideProps`), so the first load of a fresh pod shows the configured tiles. A
  browser tab reading `Homepage` instead of the configured title means the page rendered with
  no settings: check the `homepage-config` Secret and the `seed-config` initContainer.
  `docs/services/homepage-widgets-and-layout.md` has the measurement.

## Flux prunes the cluster-scoped RBAC, and substitutes each widget credential into the config Secret

- **`k8s_autodeploy` decides only whether Renovate automerges the image bump.**
- **Dropping the ClusterRole or ClusterRoleBinding from `k8s/roles/homepage/builder.py:rbac`
  deletes it live** at
  the next promotion.
- **The config Secret holds a `${<key>}` placeholder for each widget credential.** Flux
  substitutes the values from `homelab-cluster-vars`. `docs/deploy/secret-rotation.md`,
  *Rotating a value the cluster reads*, has the steps for a new value.
