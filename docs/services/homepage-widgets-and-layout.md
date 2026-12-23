# homepage widgets and layout — the CSS derivations and the per-widget record

Working-out moved off `k8s/roles/homepage/CLAUDE.md` (#2995), which a session reads on
every touch of the dashboard. The role doc keeps the editing rules; this page keeps the grid and
stat-block derivations, the browser measurements behind them, the per-widget record of what
is on the dashboard and why, and the full reasons behind each editing rule.

## The Top Row grid

The two `Top Row` columns are separate grids, so nothing aligns them on its own, and a `calc()`
pin on the calendar broke every time a tile title wrapped at a narrower width. The wrapper
gethomepage puts between a group and its list carries Tailwind's `block!`, so it can never be a
flex container and the list can never be a flex item — that is why ten attempts at a flex or
grid chain all failed.

`custom.css.j2` instead makes the group a flex column, lets the wrapper grow as a block, then
gives the list `height: calc(100% - 0.75rem)` and splits it into eight equal `minmax(0, 1fr)`
tracks with the same `0.75rem` gap the Services grid uses. The calendar spans five tracks, and
each of the three bookmark rows below it takes one. With track `t = (r - g) / 2`, a bookmark
row is half a Services row less half a gap. Nothing is a pixel constant, so it holds for
wrapped titles and every width. A Services group that renders a different row count needs
twice that many tracks, and the calendar spans all but one track per bookmark row.

Every bookmark under the calendar carries `contain: size`, as the calendar does. The tracks are
`1fr`, so the column's intrinsic height makes every track as tall as its tallest tile. Without
the containment, a tile whose name wrapped to two lines at 1280px made each track 64px, and the
column ended 124px below the Services widgets.

The Calendar group is five columns wide, and its fifteen bookmarks fill three rows, every one
drawn icon-only:

1. Gmail, YouTube, Reddit, Twitter, Jellyfin.
1. GitHub, AniList, TFT Assistant, Grafana, Longhorn.
1. n8n, code-server, Deploy, Artifacts, Docs.

Each name and description is hidden in CSS and stays in `services.yaml.j2`, because homepage's
`quicklaunch` search reads both. Deploy, Artifacts and Docs carry an `id:` starting
`calendar-tool-`, and `tests/services/homepage/test_homepage_tool_tile_favicons.py` holds each
one's icon colour against its UI's favicon.

`Top Row` is ITSELF a `div.services-group` wrapping the two column groups, so a
`:has(#my-calendar)` selector matches the outer group too and reaches the Services list — which
shipped Services eight 112px tracks and a 980px column on 2026-09-10. The selectors are scoped
with `:has(> div > ul > #my-calendar)` and `:has(> #my-calendar)` for that reason, and
`#my-calendar` carries `contain: size` so its natural height cannot outgrow the Services column
and set the row height.

### The calendar list item is sized by its grid tracks, never left at `auto`

The card carries `height: 100%`, which resolves only against a definite `<li>` height. A
stretched grid item is definite; an `align-self: start` one computes to `auto`, so the card took
its content height and a `max-height` on the `<li>` clamped only the `<li>`. An `<li>` does not
clip, so the overflow painted over the first row of links; measured at 1280px, a 360px `<li>`
holding a 460px card. `minmax(0, 1fr)` tracks keep a long event list from growing the `<li>` the
other way. `document.elementFromPoint` cannot see this — the links' stretched anchors win the
hit test — so compare `card.getBoundingClientRect().bottom` against the `<li>`'s.

### A bookmark group cannot be laid out inside `Top Row`, at any depth

Nested under `Calendar:` and as a sibling of Services and Calendar were both tried and both
silently ignored: gethomepage v1.13.2 drops the group out of `Top Row` and renders it LAST at
full width, exactly as an unlaid-out group does (#1488, #1490). Nothing logs it and every
repo-side check stays green. The personal links therefore live in the `Calendar` group of
`services.yaml.j2` as SERVICE tiles, `bookmarks.yaml.j2` is an empty list, and there is no
`Bookmarks:` layout entry. `#my-calendar { grid-column: 1 / -1 }` spans the calendar across the
whole group.

## A group's `columns:` is derived from its tile count

A count the columns do not divide leaves an orphan on the last row and a hole beside it, and in
`Top Row` it also makes the Services column overshoot the Calendar beside it — nine tiles at two
columns ran 600px against a 372px Calendar, so 228px sat dead under the Calendar and 424x120
beside Home Assistant. Three columns divides nine exactly and lands at 396px. When you add or
remove a tile in a laid-out group, re-check that the count still divides, and measure in the
browser rather than reasoning about it: `getBoundingClientRect` on the `ul.services-list` gives
the column height.

The groups split by WIDGET, not by topic. A widget-carrying tile is several lines tall and a
link-only tile is one line, so a group holding both leaves ragged holes. `Services` holds every
widget-carrying tile bar the calendar; the link-only ones sit under the calendar in the
`Calendar` group. On 2026-11-28 the `Admin & Tools` group's four tiles moved under the calendar as its
third tile row, and the group was removed.

### An icon-only tile stretches its name anchor, rather than hiding it

gethomepage renders a tile's name inside its own `<a>` carrying the same `href` as the icon
anchor. `display: none` on that anchor leaves only the 48x32 icon as a hit target inside a 165px
tile — most of the tile looks like a button and does nothing. `custom.css.j2` instead covers the
card with that anchor (`position: absolute; inset: 0`, the card is already `relative`) and hides
only the name TEXT. Verify with `document.elementFromPoint` at a tile's centre and its four
edges, not by eye.

## Stat blocks

**A clipped widget is invisible to a check on the tile's `<li>`.** gethomepage lays a widget's
stat blocks out as a non-wrapping flex row inside a card carrying Tailwind's `overflow-clip`, so
a row wider than the card is cut off on the right with no console error, no pod log and a
still-rendering tile. The clipping happens on the `div.service-card` INSIDE the `<li>`, so the
`<li>`'s own `scrollWidth` equals its `clientWidth` and reads clean — that is exactly how the
three-column change shipped having cut 63px off the Karakeep tile's fourth stat. Test every
descendant: `li.querySelectorAll('*')` filtered on `scrollWidth > clientWidth + 1 &&
clientWidth > 0`. `custom.css.j2` wraps those blocks two per row, which also equalises tile
height — every widget carries two to four stats, so all of them occupy two stat rows.

**Stat blocks are laid out by COUNT.** One spans the full width, two or four wrap two to a row,
and three span the full width. Two and four divide evenly at a 50% basis; one and three do not,
so `custom.css.j2` gives those their own basis via `:has(> :first-child:last-child)` and
`:has(> :nth-child(3):last-child)` — an only child, and a third child that is also the last. A widget whose stat count changes moves between these automatically; nothing needs
updating by hand. No widget holds three stats; every one holds one or two.

**Reserve a stat row or a whole grid row shrinks.** `.services-list` sizes each grid row to its
tallest member, so a row whose tiles all hold fewer stat rows than the rows below it drops on its
own — uniform across, visibly different down. `min-height` on `.service-container` makes the
tallest case the only case. It was two rows (`6.5rem`) while widgets carried up to four stats;
the 2026-09-10 pruning capped every widget at two, which fit one row, so it is one row
(`3.25rem`). Raise it again if a widget grows past two stats.

**Wrapped stat blocks must not grow.** `custom.css.j2` sets `flex: 0 0 calc(50% - 0.5rem)`, and
the leading `0` is load-bearing. With `flex-grow: 1` an odd stat count stretches the last block
across the full row, so a three-stat widget renders 128px, 128px, 264px against a uniform 128px
on a four-stat one — same tile height, visibly different blocks. Growth off, an odd count leaves
its last half-row empty and every block matches.

### Which stats a widget can render

The valid `fields:` names for a widget type are the `label="<type>.<name>"` list in
`src/widgets/<type>/component.jsx` upstream — not the labels the tile displays, which are
translations. Every widget here was pruned to at most two stats on 2026-09-10 at the operator's
request, and two of the requested stats do not exist: the Karakeep widget has no *unarchived*
count (`bookmarks` and `archived` are the two numbers it subtracts from, and no widget type here
can express arithmetic), and the `peanut` widget names its two `battery_charge` and `ups_status`.

Three tiles take a different shape. The Home Assistant widget has no `fields:` at all — its
`custom:` entries ARE the blocks, so pruning it means deleting entries. The Headlamp tile's
blocks come from `mappings:` paired positionally to the PromQL operands in `defaults/main.yml`,
so pruning it means editing both files together. The Karma tile carries two `customapi`
widgets under `widgets:`, one per severity, because each widget makes one request. Each POSTs
to Karma's `/alerts.json` and shows its `totalAlerts` under its own `label:`, so its headings
need no CSS rename. It reads Karma rather than Prometheus because the Loki ruler's alerts reach
Alertmanager and never Prometheus. Karma's API ignores the config's `filters.default`, so each
request sends that list itself, and
`tests/services/homepage/test_homepage_karma_tile.py::test_each_tile_request_sends_karmas_default_filters`
holds the two equal.

The `::after` rename in `custom.css.j2` uses `font-size: 0` rather than `visibility: hidden`,
because the box must be sized by the NEW text: "Battery Charge" wrapped to two lines in an 85px
block and took its whole grid row from 120px to 136px.

## The per-widget record

- **The Headlamp tile's widget reads Prometheus, not Headlamp.** Headlamp exposes no service API
  — its backend only proxies the Kubernetes API — and dialling its ClusterIP is fenced off on
  purpose (the `networkpolicy.yaml` of `k8s/roles/headlamp/builder.py`, re-asserted every deploy by that
  role's policy-probe Job). So the tile shows cluster-state counts from a `customapi` widget
  against `prometheus.<observability-ns>:9090`, with the PromQL in `defaults/main.yml` as
  `homepage_k8s_headlamp_cluster_query`. That call is cross-namespace, so `prometheus-callers`
  (`k8s/roles/netpol-baseline/builder.py:prometheus_callers`) names `homepage` — a
  widget-proxy error on that tile is the symptom of it being dropped.
- **The Longhorn widget dials `longhorn-frontend`, not `longhorn-backend`.** Longhorn's own
  chart-owned `longhorn-manager` policy admits six same-namespace components and nothing else,
  and editing it means editing an object the Longhorn deploy would revert. `longhorn-frontend`
  proxies `/v1` through as `app: longhorn-ui`, which that policy does admit. The UI pods have a
  fence of their own, `ui_policy` in `k8s/roles/longhorn/builder.py`, which admits
  `app: homepage` beside Traefik. A widget that fails with `ECONNREFUSED` on the frontend
  ClusterIP means that peer is gone. The node-local-manager trap does not apply here: the caller is a pod and the target
  is the frontend Service.
- **Three widgets are deliberately absent**, each blocked on a credential rather than on
  plumbing: Grafana (#1384 — needs a service-account token; only the admin password exists),
  CrowdSec (#1385 — a LAPI machine credential is read/write on decisions) and Healthchecks
  (#1386 — needs a project API key created in the UI). Read the issue before adding one; each
  records why it was not simply plumbed in. Traefik was a fourth (#1383 — `api.insecure: false`
  and the `DECIDED:` marker in `k8s/roles/traefik/builder_lib/routes.py:dashboard_route` mean
  `/api` is served nowhere the widget can reach); its tile was replaced by the deploy queue on
  2026-09-10, so it has no tile to add a widget to.
- **A re-added Jellyfin tile needs `version: 2`.** The tile was dropped on 2026-09-10 and stays
  dropped; this is what to do if it comes back. The widget's default v1 mappings carry Emby's
  path prefix, which this Jellyfin 404s, and which is what erred on every refresh in #1457.
  `version: 2` in the widget block selects the `SessionsV2`/`CountV2` mappings instead:
  `Sessions` and `Items/Counts`, with the key sent as an `Authorization` header and nothing
  credential-shaped in the URL. Restoring the tile is more than a `services.yaml.j2` edit — the
  `Services` group is pinned at twelve tiles over three columns, and the calendar column's
  `grid-template-rows: repeat(8, …)` in `custom.css.j2` encodes that FOUR-row count (two tracks
  per Services row), so a thirteenth tile means re-deriving both and re-measuring in the browser.
- The `docker.yaml` status dots have no k8s equivalent, so `docker.yaml.j2` renders empty and
  `services.yaml.j2` drops the matching `server:`/`container:` keys — tiles render without a dot
  rather than erroring on a `my-docker` host that does not exist here.
- The calendar's own data comes from the internal `ical-proxy`.

## The page fits the side monitor with no scroll

The operator keeps the dashboard on a side monitor whose browser window measures 1536x779 CSS
pixels at a 1.25 device pixel ratio and an 18px root font (measured 2026-12-02). Every height
on the page is in `rem`, so the 18px root makes the page 1.125x taller than a default-font
browser at the same width. At that size the page measured 1044px tall before this layout.
Three changes bring it to 702px:

- **Twelve Services tiles in four rows.** The Scrutiny, slskd and Navidrome tiles were removed
  at the operator's request, and the `scrutiny` and `slskd` entries dropped `homepage_widget`.
- **No group headings.** `custom.css.j2` hides the `Services` and `Calendar` collapse
  buttons, 32px each.
- **The footer is a fixed corner badge.** In the flow it took 120px. Fixed at the bottom
  right, it sits below the last tile row and keeps its version, update notice and refresh
  button.

The calendar shows two weeks: the row of the month grid that holds the picked day, and the row
after it. The month view draws its 42 days in one wrapping flex row with no element per week, so
`custom.css.j2` carries one rule per possible week. Each rule matches when the picked day falls
in that week and hides every day outside the two rows. The picked day is the only button with
the class `bg-black/10`. The button without `calendar-day-hover` is today, not the picked day.
ENFORCED by `tests/services/homepage/test_homepage_calendar_shows_two_weeks.py`.

Two picks show something else, because Homepage does not draw the row they need:

- A day in the grid's sixth row, such as May 30, 2027, shows its own week alone. Clicking a June
  day in that row redraws the grid from June, which brings the next week into view.
- January 1 and January 2, 2027 are missing from Homepage's grid, so picking either shows January
  3 to January 16.

The second row leaves less room for the picked day's events, so the list scrolls sooner. The
card's height comes from its grid tracks, so the page is no taller.

To check a change against the monitor, size a `homelab-ui` page to 1536x779, add
`html { font-size: 18px }`, and compare `#inner_wrapper`'s `scrollHeight` against its
`clientHeight`. The page itself never scrolls: `#inner_wrapper` does.

## `custom.js` refreshes every widget each 5 minutes, because nine tiles have no timer

In Homepage v2.11.0 a widget fetches on a timer only when its `component.jsx` passes a
`refreshInterval`. The Headlamp, Karma, Home Assistant and calendar widgets pass one. The Pihole,
Karakeep, `FreshRSS`, UPS, Speedtest, qBittorrent, Lidarr, Radarr and Sonarr tiles and the weather
do not, and no config key adds one. They fetch again only when SWR, Homepage's data library,
hears `focus` on `window` or `visibilitychange` on `document`.

`custom.js.j2` therefore fires a `focus` event every 5 minutes. SWR skips the refetch while the
tab is hidden, and it does not need the window to hold focus. Three parts depend on each other:

- **`reloadOnReturn` ignores an event whose `isTrusted` is false.** It listens for the same
  `focus`, so it would otherwise reload the page at every refresh.
- **The event is `focus`, never `visibilitychange`.** The LAN probe runs on `visibilitychange`,
  and every link is public until the probe answers.
- **The weather widget's `cache:` stays below the refresh interval.** The cache starts when the
  server's fetch ends, just after the page's timer starts. At 5 minutes, every second refresh
  would read the cache and the weather would be up to 10 minutes old.

The same event refetches `/api/hash`, so an open tab reloads after a Homepage restart and loses
any text in the search box. The operator accepted that on 2026-12-23. ENFORCED by
`tests/services/homepage/test_homepage_refreshes_widgets.py`.

## A tab reading `Homepage` means the page rendered with no settings

The browser tab title comes from `title:` in `templates/config/settings.yaml.j2`, and `Homepage`
is the app's default when it has none. The `<title>` fallback in gethomepage's
`src/pages/index.jsx` at v1.13.2 renders `initialSettings.title || "Homepage"`, and
`getStaticProps` returns `initialSettings: {}` when it renders with no settings — so a tab
reading `Homepage` says the page rendered with NO settings, not that the setting was dropped.
The `-m ui` smoke test pins the configured title for exactly this reason; issue #1399 misread a
`Homepage` failure as a stale expectation.

That is the symptom of the baked page the image ships (#1414, settled 2026-09-06 against the
pinned digest). `getStaticProps` carries no `revalidate` key, so `next build` bakes `/` into the
image against the build's own skeleton config, whose `settings.yaml` is empty. In the image:
`/app/.next/server/pages/en.json` reads `"initialSettings":{}`, `en.html` reads `<title
data-next-head="">Homepage</title>`, and `prerender-manifest.json` records
`"initialRevalidateSeconds": false` — nothing expires it. Upstream re-renders only when a
browser's stored `/api/hash` value MISMATCHES the pod's (`src/pages/index.jsx`), and a browser
with no stored value stores it and triggers nothing. A fresh pod visited only by fresh browsers
therefore served the page without settings for the container's whole life, at 1/1 and with
`probe.py health homepage` exiting 0. The `lifecycle.postStart` hook in
`k8s/roles/homepage/builder.py` calls `/api/revalidate` once at startup, which regenerates `/`
from the config the pod can read. The catch branch of `getStaticProps` is a DIFFERENT failure
and logs `<index>`; the baked page came from the success path and logs nothing, so a pod-log gate
cannot see this one.

## Incident record behind the config-edit rules

The rules in `k8s/roles/homepage/CLAUDE.md` state what to do. This section keeps the incidents that produced four of them.

- **`ingress: false` in `mode: cluster`.** The pod logged an RBAC denial on every page load for its whole life, until #1428 and #1459 found the cause. The denials buried the widget errors that matter.
- **A widget credential in `key:`, not `url:`.** `jellyfin_api_key` leaked through a query string during the 2026-09-09 Jellyfin crash loop (#1499), and the operator rotated it on 2026-09-10.
- **The Longhorn widget URL lives in `settings.yaml.j2`.** PR #1391 shipped a `url:` beside the display options in `widgets.yaml.j2`, and the tile rendered empty with the Deployment at 1/1.
- **The tile list is curated.** On 2026-09-09 nine link tiles were added, and the operator had them removed again the same day. They are routed and reachable, and the operator does not want them on the dashboard.

## A config edit alone triggers these: a credential in `key:`, `ingress: false`, `homepage_widget: true`, group names

This section and the three after it hold the full reasons behind the role doc's short rules.

- **A widget's credential goes in `key:`, never in `url:`.** Each widget's `proxy.js` logs the
  full request URL on any non-2xx, so a credential in a query string is published to the pod log
  and to Loki on the target's next outage. ENFORCED by
  `tests/services/homepage/test_homepage_widget_urls_carry_no_credentials.py`.
- **`mode: cluster` switches Ingress discovery ON unless `kubernetes.yaml.j2` says otherwise.**
  Upstream reads `traefik` and `gateway` as absent-is-off, but `ingress-list.js` destructures
  `const { ingress = true }`, so an omitted key is a cluster-wide `ingresses.networking.k8s.io`
  list on every page load. The role's ClusterRole grants no such read, so each page load logs an RBAC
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
  `k8s/roles/homepage/builder.py` calls `/api/revalidate` once at startup, which regenerates `/`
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
  `k8s/roles/homepage/builder.py` deletes it live at the next promotion. Deleting the Kustomization deletes them
  too, because the tag takes the default deletion policy.
- **The config Secret substitutes from `homelab-cluster-vars`.** Every credential the widgets
  use is a `${<key>}` placeholder in the published render. Flux substitutes the values from
  the `homelab-cluster-vars` Secret, which it decrypts from
  `secrets/cluster-vars.sops.env`. The Kustomization depends on `cluster-vars`, so a
  rotated value is live before homepage reconciles. The renderer stamps a restart checksum on
  the Deployment, so a changed value or a config edit rolls the pod. A rotation of one of
  those keys reaches homepage only through `cluster_vars.py write`. Only the operator
  runs it, after a rotation; the new value and the cluster file land in one commit. `secret_rotation.py consumers
  <key>` names every role that reads it.
