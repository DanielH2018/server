# homepage — Application dashboard

The landing dashboard (gethomepage) with service tiles, widgets and bookmarks. Its Deployment
prefers daniel-server (`node_affinity_preference` in
`k8s/roles/homepage/templates/deployment.yaml.j2`). See repo-root `CLAUDE.md` for shared
conventions.

**HISTORY —** It went live on daniel-box in E3 (2026-08-12).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=homepage` gates the rollout
- **Images:** `ghcr.io/gethomepage/homepage` (`homepage_k8s_image`), `alpine`
  (`homepage_k8s_init_image`)
- **Route:** `homepage.<domain>` · `homepage.local.<domain>`, Authelia one_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Depends on:** traefik, authelia

## Edit the .j2 files, never the live config: the emptyDir is reseeded from the Secret at every pod start

All of it renders into one Secret (`k8s/roles/homepage/templates/config-secret.yaml.j2`). The
`seed-config` initContainer mounts it read-only and copies it into the writable emptyDir the app
reads as `/app/config` (`k8s/roles/homepage/templates/deployment.yaml.j2`):

- `templates/config/{settings,bookmarks,widgets,services,docker,kubernetes}.yaml.j2` +
  `custom.css.j2` — every app config file, one level down because
  `scripts/validate/render_lib/k8s.py` parses every `templates/*.j2` as a manifest and fails a
  `lookup('template')` that names one outside `config/`
  (`scripts/validate/tests/renders/test_skip_roles_classes_hold.py::test_a_lookup_into_templates_top_level_is_flagged`).
  `services.yaml` is the tile list; edit it here and nowhere else.
- `k8s/roles/homepage/templates/icons-configmap.yaml.j2` — base64s the icons it lists from `files/` into a
  ConfigMap.

Edit the `.j2` files, never the live config: the emptyDir is reseeded from the Secret on every
pod start, so a live edit is lost at the next restart.

## A config edit alone triggers these: a credential in `key:`, `ingress: false`, `homepage_widget: true`, group names

The grid and stat-block derivations, the browser measurements behind them and the per-widget
record are in `docs/services/homepage-widgets-and-layout.md`. Read that page before you change a
`columns:` count, a tile's stats or anything in `custom.css.j2`; the rules below are the ones
that bite from a config edit alone. `docs/services/homepage-widgets-and-layout.md` also holds the
incidents behind four of them.

- **A widget's credential goes in `key:`, never in `url:`.** Each widget's `proxy.js` logs the
  full request URL on any non-2xx, so a credential in a query string is published to the pod log
  and to Loki on the target's next outage. ENFORCED by
  `tests/services/homepage/test_homepage_widget_urls_carry_no_credentials.py`.
- **`mode: cluster` switches Ingress discovery ON unless `kubernetes.yaml.j2` says otherwise.**
  Upstream reads `traefik` and `gateway` as absent-is-off, but `ingress-list.js` destructures
  `const { ingress = true }`, so an omitted key is a cluster-wide `ingresses.networking.k8s.io`
  list on every page load. `rbac.yaml.j2` grants no such read, so each page load logs an RBAC
  denial that buries the widget errors that matter.
  `ingress: false` removes the call rather than permitting it; this cluster routes with
  `IngressRoute` CRDs and owns no `Ingress` object, so the grant would list an empty set
  forever. The two halves are asserted together by
  `tests/k8s/rbac/test_k8s_manifests_rbac.py`.
- **A widget dialling a ClusterIP needs `homepage_widget: true` on the target's entry.**
  The namespace baseline admits Traefik and Prometheus, so homepage's pod-to-pod call is
  denied by default and the tile fails as a widget-proxy error while homepage stays 1/1. The
  key adds homepage to the entry's fence, and `homepage_widget_url` builds the URL only for an
  entry carrying it (`scripts/renderer/template_filters/homepage_tiles.py`, #3691). ENFORCED on the
  rendered URLs by `tests/services/homepage/test_homepage_tiles_filter.py`. So a widget also
  deploys the target's fence. Headlamp's and pihole's widgets are the two exceptions, each
  behind a `DECIDED:` marker in `services.yaml.j2`.
- **A layout entry matches a group by NAME, and an unmatched one is silently dead.** `layout:`
  in `templates/config/settings.yaml.j2` and the group headings in `services.yaml.j2` are two
  lists that must agree. A layout key naming no group does nothing; a group with no layout key
  renders *below* every laid-out group at one column wide. Neither state errors, logs, or fails
  a render — check both files when a group appears in the wrong place or a column count has no
  effect.
- **`fields:` picks which blocks a widget renders, and an unknown name is dropped silently.**
  The valid names are upstream's, not the labels the tile displays, and some tiles take their
  blocks from somewhere other than `fields:` — the per-widget shapes are on the docs page.
- **A tile's `href` comes from the entry's `hostname`** through `homepage_href`. The tiles
  stay hand-placed, because their order is measured layout.

## Block headings are renamed in CSS; Karma sends its own filters; Longhorn is configured across two files

- **A block's HEADING cannot be changed in config — it is renamed in CSS.** `block.jsx` renders
  `t(label)`, an i18n lookup against a translation file baked into the image, and `fields:`
  selects which blocks render rather than what they are called. `custom.css.j2` collapses the
  original text and supplies the replacement as an `::after` `content`, for qBittorrent,
  Speedtest, Karakeep and UPS. Tiles are matched by `href` so a reorder cannot mislabel one; the
  block index within a tile is positional and must agree with that widget's `fields:` order,
  ENFORCED by `tests/services/homepage/test_homepage_block_label_overrides.py`. A widget that
  takes a `label:` per block, `customapi` or `prometheusmetric`, names its blocks in config and
  needs no rename; the Karma tile is one.
- **The Karma tile counts what Karma shows.** Its two `customapi` widgets ask Karma's
  `/alerts.json` for the critical and the warning count, because Prometheus never sees the Loki
  ruler's alerts. Karma's API ignores the config's `filters.default`, so each request repeats
  that list, held equal by
  `tests/services/homepage/test_homepage_karma_tile.py::test_each_tile_request_sends_karmas_default_filters`.
  A filter added to Karma's defaults goes into the tile's requests in the same change.
- **The Longhorn widget is configured across TWO files, and the wrong half is silent.**
  `providers.longhorn.url` in `templates/config/settings.yaml.j2` holds the connection;
  `templates/config/widgets.yaml.j2` holds only the display options. A `url:` written beside
  those options is ignored — the pod logs `<longhorn> Missing Longhorn URL` every refresh, the
  tile renders empty, and the Deployment stays 1/1. ENFORCED by
  `tests/services/homepage/test_homepage_longhorn_widget_url.py`.

## The tile list is curated, and the image ships a render of `/` that only a startup hook replaces

- **The tile list is CURATED, not a census of what is routed.** Nine routed link tiles are
  deliberately absent, because the operator does not want them on the dashboard. Do not
  "restore" them by comparing `services.yaml.j2` against `containers_list`. `livesync` is absent
  for a different reason: it has no IngressRoute at all.
- **The image ships a render of `/` made with no settings, and only a startup hook replaces
  it.** `next build` bakes the page, nothing expires it, and the pod serves it at 1/1 with
  `probe.py health homepage` exiting 0. The `lifecycle.postStart` hook in
  `templates/deployment.yaml.j2` calls `/api/revalidate` once at startup, which regenerates `/`
  from the config the pod can read. ENFORCED by the `homepage-revalidates-on-start` row of
  `tests/k8s/rendered_properties/_workload_property_rows.py`; a browser tab reading
  `Homepage` is the symptom, and the measurements are on the docs page.

## Flux prunes the cluster-scoped RBAC, and a rotated config key reaches homepage only through cluster_vars.py write

- **Flux applies it.** Its `containers_list` entry is
  in `k8s/services.yml`, so nothing applies it by hand, and a merged change reaches the cluster when
  `promote` publishes and verifies the next bundle. Its image-bump PRs therefore draw no
  `land-wait` and no `probe.py health` run. authelia and traefik are flux-owned too, so the
  Kustomization lists them in `dependsOn`, and Flux applies this tag only after their
  Kustomizations are Ready.
- **Its rollout.** The Kustomization's `wait` holds the rollout.
  `k8s_autodeploy` gates no apply: Flux applies every merged change. It still decides whether
  Renovate automerges the image bump.
- **Flux prunes the cluster-scoped RBAC.** Flux prunes by its own inventory, which holds the ClusterRole and
  ClusterRoleBinding, so dropping one from
  `rbac.yaml.j2` deletes it live at the next promotion. Deleting the Kustomization deletes them
  too, because the tag takes the default deletion policy.
- **The config Secret substitutes from `homelab-cluster-vars`.** Every credential the widgets
  use is a `${<key>}` placeholder in the published render. Flux substitutes the values from
  the `homelab-cluster-vars` Secret, which it decrypts from
  `secrets/cluster-vars.sops.env`. The Kustomization depends on `cluster-vars`, so a
  rotated value is live before homepage reconciles. The renderer stamps a restart checksum on
  the Deployment, so a changed value or a config edit rolls the pod. A rotation of one of
  those keys reaches homepage only through `cluster_vars.py write`. The operator runs it after
  a hand rotation, and the rotation cron runs it after it rotates an `auto`-tier key; either
  way the new value and the cluster file land in one commit. `secret_rotation.py consumers
  <key>` names every role that reads it.
